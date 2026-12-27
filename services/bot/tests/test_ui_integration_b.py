"""Integration tests (part B) for the Telegram UI overhaul: LMS, study, routines, status.

``main.build_application`` runs with a fake token and real ``telegram.Update`` objects go
through ``process_update``. Only the HTTP layer of ``telegram.Bot`` and the providers
(router, Hindsight, Moodle) are replaced. Part A lives in tests/test_ui_integration.py.

Requirements 5, 6, 7, 9, 13.1 (task 11.4).
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from telegram import Bot

from app import texts
from app.ai.openrouter import RouterStatus
from app.lms.client import MoodleClient
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, Course, ScheduleEntry
from app.lms.notify import SNOOZE_KEY
from app.lms.parse import parse_contents
from app.lms.schedule_source import PayloadScheduleSource
from app.lms.store import LmsStore
from app.lms.sync import LmsSync
from app.memory.hindsight import Fact
from app.routines.ui import LIST_STATUS_EMOJI
from app.study import courses
from app.telegram_format import escape_html
from app.ui import copy, prompts
from tests.conftest import FakeClock
from tests.lms_helpers import FakeMoodle, fixture, make_config, no_sleep
from tests.test_integration_wiring import WiringHarness
from tests.test_routing_followup import USER_ID, RecordingRouter

NOW = datetime(2025, 6, 10, 9, 0, tzinfo=LOCAL_TZ).astimezone(timezone.utc)  # Tuesday 09:00 WITA
NOW_TS = int(NOW.timestamp())
QUIZ_QUESTION = "Apa itu PK?"
QUIZ_ANSWER = "Kunci <utama> & unik"
SCHEDULE_TEXT = "tiap hari jam 09:00 WITA ingatkan minum obat"
QUIZ_JSON = json.dumps({"quiz": {"question": QUIZ_QUESTION, "expected_answer": QUIZ_ANSWER}})


def run(coro):
    return asyncio.run(coro)


# --- fakes -------------------------------------------------------------------------


class UiRouter(RecordingRouter):
    """Answers the quiz prompt with JSON and reports a fixed model status."""

    async def chat(self, messages, **kw):
        if messages[0]["content"] == texts.STUDY_QUIZ_SYSTEM_PROMPT:
            self.calls.append("quiz")
            return SimpleNamespace(text=QUIZ_JSON, model="m")
        return await super().chat(messages, **kw)

    def status(self):
        return RouterStatus(True, ("model-a", "model-b"), 3, 2, "model-a", 1.0)


class StudyReader:
    """Hindsight stand-in: one memory fact in the study bank."""

    async def list_memories(self, bank_id, limit, offset):
        return [Fact("f1", "Primary key itu unik", "courses/BD/catatan.md")] if offset == 0 else []

    async def discover_banks(self):
        return ("personal", "courses")

    def fallback_banks(self):
        return ("personal",)


# --- harness -----------------------------------------------------------------------


class UiHarness(WiringHarness):
    def __init__(self, tmp_path, monkeypatch, clock=None):
        super().__init__(tmp_path, monkeypatch, clock)
        self.router = UiRouter()
        self.app.bot_data["router"] = self.router
        self.app.bot_data["hindsight"] = StudyReader()
        self.lms_sync = None
        self.moodle = None
        self.sent_ids: list[int] = []  # message ids of messages the LMS send function sent

    def close(self):
        try:
            if self.lms_sync is not None:
                run(self.lms_sync.aclose())  # closes the LmsStore and the Moodle client
        finally:
            super().close()

    # --- LMS wiring (what main._setup_lms does, with a fake Moodle transport) ---

    def enable_lms(self, clock, seed=True, moodle=None):
        config = make_config()
        self.moodle = moodle or FakeMoodle()
        client = MoodleClient(config, transport=self.moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)
        bot = self.app.bot

        async def send(text, markup=None, *, parse_mode=None):
            extra = {"reply_markup": markup} if markup is not None else {}
            sent = await bot.send_message(chat_id=USER_ID, text=text, **extra)
            self.sent_ids.append(sent.message_id)
            return sent

        store = LmsStore(":memory:")
        self.lms_sync = LmsSync(config, store, client, PayloadScheduleSource(), send, clock)
        self.app.bot_data["lms_sync"] = self.lms_sync
        if seed:
            seed_store(store)
        return self.lms_sync

    # --- delivery ---

    async def atap_on(self, data, mid, text="kartu"):
        """Tap a button on bot message ``mid`` whose text is ``text``."""
        self.api.clear()
        message = self._message(text, mid, user_id=1)
        await self.adeliver(
            {
                "update_id": next(self._update_ids),
                "callback_query": {
                    "id": "cb1",
                    "chat_instance": "ci",
                    "from": {"id": USER_ID, "is_bot": False, "first_name": "T"},
                    "data": data,
                    "message": message,
                },
            }
        )

    # --- inspection ---

    def calls(self, endpoint):
        return [d for e, d in self.api if e == endpoint]

    def edits(self):
        return self.calls("editMessageText")

    def sends(self):
        return self.calls("sendMessage")

    def toasts(self):
        return [d.get("text") for d in self.calls("answerCallbackQuery")]


def seed_store(store: LmsStore) -> None:
    store.replace_courses([Course(11, "PW", "Pemrograman Web"), Course(12, "BD", "Basis Data")])
    store.replace_schedule(
        [
            ScheduleEntry(11, "Pemrograman Web", 0, "08:00", "09:40", "Ruang A2.1"),
            ScheduleEntry(12, "Basis Data", 2, "10:00", "11:40", "Online"),
        ]
    )
    store.replace_assignments(
        [
            Assignment("assign:5", 11, "Pemrograman Web", "Tugas 1 API", NOW_TS + 30 * 3600),
            Assignment("assign:6", 12, "Basis Data", "Laporan ERD", NOW_TS + 5 * 86400),
        ]
    )
    store.upsert_materials(parse_contents(Course(11, "PW", "Pemrograman Web"), fixture("contents")), 5, baseline=True)
    for key in ("last_ok_ts", "last_sync_ts"):
        store.set_state(key, str(NOW_TS))
    store.set_state("last_status", "ok")


def rows_of(data):
    """``[[(text, callback_data), ...], ...]`` of the reply_markup in an API payload."""
    markup = data.get("reply_markup")
    if markup is None:
        return []
    keyboard = getattr(markup, "inline_keyboard", None)
    if keyboard is None:
        keyboard = markup["inline_keyboard"]
    return [[(b.text, b.callback_data) for b in row] for row in keyboard]


def flat(data):
    return [b for row in rows_of(data) for b in row]


def callbacks(data):
    return [cb for _, cb in flat(data)]


def labels(data):
    return [t for t, _ in flat(data)]


def has_footer(data, back):
    """The last row is ``« Kembali`` -> ``back`` and ``🏠 Menu`` -> ``nv:h``."""
    rows = rows_of(data)
    return bool(rows) and rows[-1] == [(copy.BACK, back), (copy.MENU, "nv:h")]


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = UiHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.close()


@pytest.fixture
def hl(tmp_path, monkeypatch):
    """Harness with a fixed clock and a seeded, enabled LMS."""
    harness = UiHarness(tmp_path, monkeypatch, FakeClock(NOW))
    try:
        harness.enable_lms(harness.clock)
        yield harness
    finally:
        harness.close()


@pytest.fixture
def hl_empty(tmp_path, monkeypatch):
    harness = UiHarness(tmp_path, monkeypatch, FakeClock(NOW))
    try:
        harness.enable_lms(harness.clock, seed=False)
        yield harness
    finally:
        harness.close()


# =====================================================================================
# (1) LMS hub, tabs and commands (Requirement 6)
# =====================================================================================


def test_lms_command_sends_hub_with_keyboard(hl):
    run(hl.asend("/lms", 1))
    (sent,) = hl.sends()
    assert sent["text"].startswith("<b>🎓 Kuliah / LMS</b>")
    assert callbacks(sent)[:5] == ["nv:lm:t", "nv:lm:j", "nv:lm:m", "nv:lm:sy", "nv:lm:z"]
    assert rows_of(sent)[-1] == [(copy.BACK, "nv:h")]


def test_lms_tabs_edit_the_same_message_in_place(hl):
    async def scenario():
        seen = {}
        for data in ("nv:lm:t", "nv:lm:j:0", "nv:lm:j:1", "nv:lm:j:2", "nv:lm:m", "nv:lm:z"):
            await hl.atap_on(data, 801, text="hub")
            assert hl.sends() == [], data
            (edit,) = hl.edits()
            assert edit["message_id"] == 801 and edit["chat_id"] == USER_ID, data
            assert has_footer(edit, "nv:lm"), data
            seen[data] = edit["text"]
        assert "Tugas 1 API" in seen["nv:lm:t"]
        assert "Pemrograman Web" not in seen["nv:lm:j:0"] and "Tidak ada jadwal" in seen["nv:lm:j:0"]
        assert "10:00-11:40 Basis Data" in seen["nv:lm:j:1"]
        assert seen["nv:lm:j:2"].index("Senin:") < seen["nv:lm:j:2"].index("Rabu:")
        assert seen["nv:lm:m"].startswith("<b>📚 Materi terbaru")
        assert copy.LMS_SNOOZE_MENU in seen["nv:lm:z"]

    run(scenario())


def test_lms_jadwal_filter_row_and_snooze_choices(hl):
    async def scenario():
        await hl.atap_on("nv:lm:j:1", 801)
        (edit,) = hl.edits()
        assert rows_of(edit)[0] == [
            (copy.LMS_BTN_TODAY, "nv:lm:j:0"),
            (copy.LMS_BTN_TOMORROW, "nv:lm:j:1"),
            (copy.LMS_BTN_WEEK, "nv:lm:j:2"),
        ]
        await hl.atap_on("nv:lm:z", 801)
        (edit,) = hl.edits()
        assert callbacks(edit)[:3] == ["nv:lm:z:3", "nv:lm:z:8", "nv:lm:z:24"]

    run(scenario())


def test_lms_snooze_then_resume_edit_in_place(hl):
    async def scenario():
        await hl.atap_on("nv:lm:z:3", 801)
        assert hl.sends() == []
        (edit,) = hl.edits()
        assert edit["message_id"] == 801
        assert "dijeda sampai 12:00 WITA" in edit["text"]
        assert (copy.LMS_BTN_RESUME, "nv:lm:zc") in flat(edit)
        assert rows_of(edit)[-1] == [(copy.BACK, "nv:h")]  # the hub keeps its own Kembali
        assert hl.lms_sync.store.get_state(SNOOZE_KEY) == str(NOW_TS + 3 * 3600)
        await hl.atap_on("nv:lm:zc", 801)
        assert hl.sends() == []
        (edit,) = hl.edits()
        assert edit["message_id"] == 801 and "Notifikasi: aktif" in edit["text"]
        assert (copy.LMS_BTN_SNOOZE, "nv:lm:z") in flat(edit)
        assert hl.lms_sync.store.get_state(SNOOZE_KEY) is None

    run(scenario())


def test_lms_empty_store_shows_friendly_state_with_sync_button(hl_empty):
    async def scenario():
        await hl_empty.atap_on("nv:lm:t", 801)
        (edit,) = hl_empty.edits()
        assert edit["text"] == texts.LMS_NO_DATA
        assert (copy.LMS_BTN_SYNC, "nv:lm:sy") in flat(edit)
        assert has_footer(edit, "nv:lm")
        await hl_empty.atap_on("nv:lm:j:0", 801)
        (edit,) = hl_empty.edits()
        assert edit["text"] == copy.LMS_JADWAL_EMPTY
        assert (copy.LMS_BTN_SYNC, "nv:lm:sy") in flat(edit)
        await hl_empty.atap_on("nv:lm", 801)
        (edit,) = hl_empty.edits()
        assert texts.LMS_NO_DATA in edit["text"] and "belum pernah" in edit["text"]
        assert copy.LMS_BTN_SYNC_NOW in labels(edit)

    run(scenario())


def test_lms_sync_button_runs_one_sync_and_shows_result(hl):
    async def scenario():
        calls = []
        original = hl.lms_sync.run_once

        async def counted():
            calls.append(1)
            return await original()

        hl.lms_sync.run_once = counted
        await hl.atap_on("nv:lm:sy", 801)
        assert len(calls) == 1
        assert hl.sends() == []
        first, final = hl.edits()
        assert first["text"] == texts.LMS_SYNC_STARTED and first["message_id"] == 801
        assert final["message_id"] == 801 and final["text"].startswith("<b>🎓 Kuliah / LMS</b>")
        assert "Sinkronisasi selesai" in final["text"]
        assert copy.LMS_BTN_SYNC_NOW in labels(final)

    run(scenario())


def test_lms_second_sync_tap_while_running_does_not_start_another(hl):
    async def scenario():
        calls = []
        gate = asyncio.Event()
        original = hl.lms_sync.run_once

        async def gated():
            calls.append(1)
            await gate.wait()
            return await original()

        hl.lms_sync.run_once = gated
        first = asyncio.create_task(hl.atap_on("nv:lm:sy", 801))
        for _ in range(200):
            await asyncio.sleep(0)
            if calls:
                break
        assert len(calls) == 1
        # The second tap is delivered while the first sync still waits (shared api list).
        before = len(hl.api)
        await hl.adeliver(
            {
                "update_id": next(hl._update_ids),
                "callback_query": {
                    "id": "cb2",
                    "chat_instance": "ci",
                    "from": {"id": USER_ID, "is_bot": False, "first_name": "T"},
                    "data": "nv:lm:sy",
                    "message": hl._message("hub", 802, user_id=1),
                },
            }
        )
        second = [d for e, d in hl.api[before:] if e == "editMessageText" and d["message_id"] == 802]
        assert second and copy.LMS_SYNC_RUNNING in second[-1]["text"]
        assert len(calls) == 1
        gate.set()
        await first
        assert len(calls) == 1

    run(scenario())

def test_lms_commands_reply_through_new_screens(hl):
    async def scenario():
        out = await hl.asend("/tugas", 1)
        (sent,) = hl.sends()
        assert "Tugas 1 API" in out[0] and has_footer(sent, "nv:lm")
        out = await hl.asend("/jadwal besok", 2)
        (sent,) = hl.sends()
        assert "Basis Data" in out[0]
        assert [cb for cb in callbacks(sent)[:3]] == ["nv:lm:j:0", "nv:lm:j:1", "nv:lm:j:2"]
        out = await hl.asend("/materi silabus", 3)
        (sent,) = hl.sends()
        assert "Silabus" in out[0] and "Slide" not in out[0]
        assert has_footer(sent, "nv:lm:m")  # a search result goes back to the materi list
        out = await hl.asend("/materi", 4)
        (sent,) = hl.sends()
        assert out[0].startswith("<b>📚 Materi terbaru") and (copy.LMS_BTN_SEARCH, "nv:lm:ms") in flat(sent)

    run(scenario())


def test_lms_disabled_replies_with_disabled_text(h):
    async def scenario():
        for mid, command in enumerate(("/lms", "/tugas", "/jadwal", "/materi"), start=1):
            assert await h.asend(command, mid) == [texts.LMS_DISABLED], command
        await h.atap_on("nv:lm:t", 801)
        (edit,) = h.edits()
        assert texts.LMS_DISABLED in edit["text"]
        assert callbacks(edit) == ["nv:h"]

    run(scenario())


# =====================================================================================
# (2) LMS notices from the sync notify path (Requirement 6)
# =====================================================================================


async def produce_notice(h):
    """Baseline sync, then a sync that sees a new assignment. Returns the notice payload."""
    await h.lms_sync.run_once()  # first run only records a baseline
    assert h.sent_ids == []
    events = fixture("action_events")
    events["events"].append(
        {"id": 905, "name": "Tugas Baru is due", "eventtype": "due", "modulename": "assign",
         "instance": 7, "timesort": 1750300000, "course": {"id": 11, "fullname": "Pemrograman Web"}}
    )
    h.moodle.responses["core_calendar_get_action_events_by_timesort"] = events
    h.api.clear()
    assert (await h.lms_sync.run_once()).sent == 1
    (notice,) = h.sends()
    return notice, h.sent_ids[-1]


def test_notice_carries_tugas_and_snooze_buttons(hl_empty):
    notice, _ = run(produce_notice(hl_empty))
    assert "Tugas Baru" in notice["text"]
    assert flat(notice) == [(copy.LMS_NOTICE_BTN_TUGAS, "ln:t"), (copy.LMS_NOTICE_BTN_SNOOZE, "ln:z3")]
    assert len(rows_of(notice)) == 1


def test_notice_tugas_button_edits_into_tugas_screen(hl_empty):
    async def scenario():
        notice, mid = await produce_notice(hl_empty)
        await hl_empty.atap_on("ln:t", mid, text=notice["text"])
        assert hl_empty.sends() == []
        (edit,) = hl_empty.edits()
        assert edit["message_id"] == mid
        assert edit["text"].startswith("<b>📝 Tugas belum dikumpulkan")
        assert "Tugas Baru" in edit["text"]
        assert has_footer(edit, "nv:lm")

    run(scenario())


def test_notice_snooze_button_stores_three_hours_and_removes_keyboard(hl_empty):
    async def scenario():
        notice, mid = await produce_notice(hl_empty)
        await hl_empty.atap_on("ln:z3", mid, text=notice["text"])
        assert hl_empty.sends() == []
        (edit,) = hl_empty.edits()
        assert edit["message_id"] == mid
        assert edit["text"].startswith(notice["text"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        assert "Jeda sampai 12:00 WITA" in edit["text"]
        assert rows_of(edit) == []
        assert hl_empty.lms_sync.store.get_state(SNOOZE_KEY) == str(NOW_TS + 3 * 3600)
        assert copy.LMS_NOTICE_SNOOZE_TOAST in hl_empty.toasts()

    run(scenario())


def test_keepalive_token_alert_has_no_buttons(tmp_path, monkeypatch):
    harness = UiHarness(tmp_path, monkeypatch, FakeClock(NOW))
    try:
        harness.enable_lms(
            harness.clock, seed=False,
            moodle=FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")}),
        )
        harness.api.clear()
        run(harness.lms_sync.keepalive())
        (alert,) = harness.sends()
        assert "invalidtoken" in alert["text"]
        assert alert.get("reply_markup") is None
    finally:
        harness.close()


def test_sync_token_alert_has_no_buttons(tmp_path, monkeypatch):
    harness = UiHarness(tmp_path, monkeypatch, FakeClock(NOW))
    try:
        harness.enable_lms(
            harness.clock, seed=False,
            moodle=FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")}),
        )
        harness.api.clear()
        run(harness.lms_sync.run_once())
        (alert,) = harness.sends()
        assert alert.get("reply_markup") is None
    finally:
        harness.close()


# =====================================================================================
# (3) Study hub and quiz buttons (Requirement 7)
# =====================================================================================


def start_quiz(h):
    courses.set_scope(h.store, courses.ALL_SCOPE)
    run(h.asend("/quiz", 1))
    (sent,) = h.sends()
    quiz = h.store.get_active_quiz()
    assert quiz is not None
    return sent, quiz


def test_study_hub_is_edited_in_place(h):
    run(h.atap_on("nv:st", 801, text="menu"))
    assert h.sends() == []
    (edit,) = h.edits()
    assert edit["message_id"] == 801
    assert edit["text"].startswith(f"<b>{copy.STUDY_HUB_TITLE}</b>")
    assert copy.STUDY_HUB_SCOPE_NONE in edit["text"]
    assert callbacks(edit) == ["sq:r", "sq:n", "sq:p", "nv:h"]


def test_quiz_message_carries_the_three_quiz_buttons(h):
    sent, quiz = start_quiz(h)
    assert QUIZ_QUESTION in sent["text"]
    assert rows_of(sent) == [
        [(copy.STUDY_BTN_QUIZ_AGAIN, "sq:n"), (copy.STUDY_BTN_CHANGE, "sq:m")],
        [(copy.STUDY_BTN_SHOW_ANSWER, "sq:a")],
    ]
    assert "Kuis Lagi" in copy.STUDY_BTN_QUIZ_AGAIN and "Ganti Matkul" in copy.STUDY_BTN_CHANGE
    assert "Lihat Jawaban" in copy.STUDY_BTN_SHOW_ANSWER
    assert quiz.expected_answer == QUIZ_ANSWER


def test_show_answer_sends_escaped_answer_and_keeps_quiz_open(h):
    _, quiz = start_quiz(h)
    run(h.atap_on("sq:a", quiz.quiz_message_id, text="kuis"))
    assert h.edits() == []
    (reveal,) = h.sends()
    assert reveal["parse_mode"] == "HTML"
    assert reveal["text"] == copy.STUDY_ANSWER_REVEAL.format(answer="Kunci &lt;utama&gt; &amp; unik")
    assert h.toasts() == [None]
    after = h.store.get_active_quiz()
    assert after.answered_at is None and after.quiz_message_id == quiz.quiz_message_id


def test_stale_show_answer_changes_nothing(h):
    _, quiz = start_quiz(h)
    run(h.atap_on("sq:a", quiz.quiz_message_id + 1, text="kuis lama"))
    assert h.sends() == [] and h.edits() == []
    assert h.toasts() == [copy.STALE_BUTTON]
    after = h.store.get_active_quiz()
    assert after == quiz and after.answered_at is None


def test_show_answer_without_any_quiz_is_stale(h):
    run(h.atap_on("sq:a", 801, text="kuis"))
    assert h.sends() == [] and h.edits() == []
    assert h.toasts() == [copy.STALE_BUTTON]
    assert h.store.get_active_quiz() is None


# =====================================================================================
# (4) Routines (Requirement 5)
# =====================================================================================


def create_routine(h, mid):
    run(h.asend(f"/routine baru {SCHEDULE_TEXT}", mid))
    (draft_id,) = h.draft_ids()
    run(h.atap_on(f"rd:s:{draft_id}", 800 + mid, text="kartu"))
    return next(iter(h.routines().values()))


def test_routine_list_shows_status_labels_and_new_button(h):
    active = create_routine(h, 1)
    before = set(h.draft_ids())
    run(h.asend(f"/routine baru {SCHEDULE_TEXT} dua", 2))
    (draft_id,) = set(h.draft_ids()) - before
    run(h.atap_on(f"rd:s:{draft_id}", 802, text="kartu"))
    paused = next(r for r in h.routines().values() if r.id != active.id)
    h.app.bot_data["routine_repo"].pause_routine(paused.id, datetime.now(timezone.utc))
    run(h.asend("/routine", 3))
    (sent,) = h.sends()
    names = labels(sent)
    assert any(n.startswith("🟢") for n in names)
    assert any(n.startswith("⏸") for n in names)
    assert LIST_STATUS_EMOJI["active"] == "🟢"
    assert rows_of(sent)[-1] == [(copy.ROUTINE_BTN_NEW, "rt:new")]


def test_routine_new_button_sends_force_reply_and_reply_creates_draft(h):
    async def scenario():
        await h.atap_on("rt:new", 801, text="daftar")
        (prompt,) = h.sends()
        assert prompt["text"] == copy.ROUTINE_NEW_PROMPT_TEXT
        assert type(prompt["reply_markup"]).__name__ == "ForceReply"
        stored = h.store.settings_with_prefix(prompts.PROMPT_PREFIX)
        assert len(stored) == 1 and json.loads(stored[0][1])["k"] == "routine_new"
        prompt_id = int(stored[0][0][len(prompts.PROMPT_PREFIX):])
        # a reply with a schedule text creates a draft card
        out = await h.asend(SCHEDULE_TEXT, 10, reply_to=prompt_id)
        assert any("Draf rutinitas" in t for t in out)
        assert len(h.draft_ids()) == 1
        assert h.captured(10) is None  # never saved as a note
        card_from_reply = [d for d in h.sends() if "Draf rutinitas" in d["text"]][0]
        # the same text through /routine baru gives the same card
        await h.asend(f"/routine baru {SCHEDULE_TEXT}", 11)
        card_from_command = [d for d in h.sends() if "Draf rutinitas" in d["text"]][0]
        assert card_from_reply["text"] == card_from_command["text"]
        assert callbacks(card_from_reply)[0].startswith("rd:s:") and len(h.draft_ids()) == 2

    run(scenario())


def test_home_card_routines_button_edits_in_place_with_back(h):
    async def scenario():
        await h.asend("/menu", 1)
        (card,) = h.sends()
        assert ("⏰ Rutinitas", "nv:rt") in flat(card)
        await h.atap_on("nv:rt", 801, text="home")
        assert h.sends() == []
        (edit,) = h.edits()
        assert edit["message_id"] == 801
        assert rows_of(edit)[-1] == [(copy.BACK, "nv:h")]
        assert (copy.ROUTINE_BTN_NEW, "rt:new") in flat(edit)
        assert edit["text"] == escape_html(texts.ROUTINE_LIST_EMPTY)

    run(scenario())


# =====================================================================================
# (5) Status and model (Requirement 9)
# =====================================================================================


def test_status_button_edits_status_screen_and_refresh_edits_again(h):
    async def scenario():
        await h.atap_on("nv:sx", 801, text="home")
        assert h.sends() == []
        (first,) = h.edits()
        assert first["message_id"] == 801
        assert first["text"].startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>")
        assert "model-a" in first["text"] and "model-b" in first["text"]
        assert (copy.REFRESH, "nv:sx") in flat(first)
        assert rows_of(first)[-1] == [(copy.BACK, "nv:h")]
        await h.atap_on("nv:sx", 801, text=first["text"])
        assert h.sends() == []
        (second,) = h.edits()
        assert second["message_id"] == 801
        assert second["text"].startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>") and "model-a" in second["text"]
        assert (copy.REFRESH, "nv:sx") in flat(second)

    run(scenario())


def test_status_and_model_commands_still_reply(h):
    async def scenario():
        out = await h.asend("/status", 1)
        assert len(out) == 1 and out[0].startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>")
        assert "model-a" in out[0]
        out = await h.asend("/model", 2)
        assert len(out) == 1 and "model-a" in out[0] and "model-b" in out[0]
        (sent,) = h.sends()
        assert (copy.REFRESH, "nv:sx") in flat(sent)
        assert h.router.calls == []

    run(scenario())
