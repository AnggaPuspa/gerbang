"""Integration tests for the full wiring of the real application.

``main.build_application`` runs with a fake token and real ``telegram.Update``
objects go through ``process_update``. Only the HTTP layer of ``telegram.Bot``
(see ``Harness``) and the external providers (speech to text, vision, link
fetching, the language model) are replaced.

Requirements 20.2, 20.3, 27.1, 30.1, 33.2, 33.3, 33.7, 33.8.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from telegram import Update

from app import main, texts
from app.capture import links as links_mod
from app.capture.service import CaptureQueue, CaptureService
from app.routines.engine import RoutineEngine
from app.routines.runner import RoutineRunner
from tests.conftest import FakeClock, FakeRouter, FakeTranscriber, FakeVision
from tests.test_routing_followup import (
    CHAT_ID,
    FOLLOWUP_ANSWER,
    OTHER_ID,
    USER_ID,
    Harness,
    RecordingRouter,
)

ASK_ANSWER = "JAWABAN-ASK-OK"
PAGE = (
    "<html><head><title>Judul Halaman</title></head><body><p>"
    + "Kalimat isi halaman yang cukup panjang. " * 12
    + "</p></body></html>"
)
JPEG = bytearray(b"\xff\xd8\xff\xe0" + b"0" * 64)


class FakeLinks:
    async def fetch(self, url):
        return links_mod.FetchResult(url, "text/html; charset=utf-8", PAGE.encode(), False)


class AskRouter(RecordingRouter):
    async def chat(self, messages, **kw):
        if messages[0]["content"] == texts.ASK_SYSTEM_PROMPT:
            self.calls.append("ask")
            return SimpleNamespace(text=ASK_ANSWER)
        return await super().chat(messages, **kw)


class WiringHarness(Harness):
    """Harness with fake providers behind the real capture service."""

    def __init__(self, tmp_path, monkeypatch, clock=None):
        super().__init__(tmp_path, monkeypatch)
        data = self.app.bot_data
        data["capture_service"] = CaptureService(
            self.store,
            str(self.settings.notes_dir),
            self.settings,
            FakeTranscriber("eh halo dunia"),
            FakeVision("Sebuah kucing di sofa.", "MENU"),
            FakeLinks(),
            FakeRouter(["Hasil rapi."]),
            None,
            downloader=self._download,
        )
        data["capture_queue"] = CaptureQueue(2)
        self.router = AskRouter()
        data["router"] = self.router
        self.clock = clock
        if clock is not None:
            self._install_clock(clock)

    @staticmethod
    async def _download(file_id):
        if file_id.startswith("photo"):
            return bytearray(JPEG), "photos/f.jpg"
        return bytearray(b"audio-bytes"), "voice/f.oga"

    def _install_clock(self, clock):
        data = self.app.bot_data
        settings, bot = self.settings, self.app.bot
        repo = data["routine_repo"]
        runner = RoutineRunner(
            repo, self.store, data["hindsight"], data["router"], settings, bot,
            settings.allowed_user_id, clock,
        )
        data["clock"] = clock
        data["routine_runner"] = runner
        data["routine_engine"] = RoutineEngine(
            repo, self.store, runner, bot, settings.allowed_user_id, clock,
            settings.followup_idle_minutes,
        )

    # --- delivery that also waits for tasks spawned by handlers (capture queue) ---

    async def adeliver(self, payload):
        before = set(asyncio.all_tasks())
        update = Update.de_json(payload, self.app.bot)
        await self.app.process_update(update)
        me = asyncio.current_task()
        while True:
            pending = [
                t for t in asyncio.all_tasks()
                if t not in before and t is not me and not t.done()
            ]
            if not pending:
                return
            await asyncio.gather(*pending)

    def _deliver(self, payload):
        asyncio.run(self.adeliver(payload))

    def _raw_payload(self, mid, user_id=USER_ID, **fields):
        return {
            "update_id": next(self._update_ids),
            "message": {
                "message_id": mid,
                "date": int(time.time()),
                "chat": {"id": CHAT_ID, "type": "private"},
                "from": {"id": user_id, "is_bot": False, "first_name": "T"},
                **fields,
            },
        }

    def send_raw(self, mid, user_id=USER_ID, **fields):
        self.api.clear()
        self._deliver(self._raw_payload(mid, user_id, **fields))
        return self.sent_texts()

    async def asend(self, text, mid, user_id=USER_ID, reply_to=None):
        self.api.clear()
        await self.adeliver(
            {
                "update_id": next(self._update_ids),
                "message": self._message(text, mid, user_id, reply_to),
            }
        )
        return self.sent_texts()

    async def atap(self, data, user_id=USER_ID, mid=800):
        self.api.clear()
        await self.adeliver(
            {
                "update_id": next(self._update_ids),
                "callback_query": {
                    "id": "cb1",
                    "chat_instance": "ci",
                    "from": {"id": user_id, "is_bot": False, "first_name": "T"},
                    "data": data,
                    "message": self._message("kartu", mid, user_id=1),
                },
            }
        )

    # --- inspection ---

    def has_button(self, data):
        return any(data in repr(d.get("reply_markup")) for e, d in self.api)

    def routines(self):
        return {r.name: r for r in self.app.bot_data["routine_repo"].list_routines()}

    def draft_ids(self):
        with self.store.transaction() as conn:
            return [r["id"] for r in conn.execute("SELECT id FROM routine_draft")]

    def sent_with(self, needle):
        return [t for t in self.sent_texts() if needle in t]


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = WiringHarness(tmp_path, monkeypatch)
    try:
        yield harness
    finally:
        harness.close()


def run_phase(h, scenario):
    """Real startup order and shutdown around one scenario, in one event loop."""

    async def go():
        await main.on_startup(h.app)
        try:
            return await scenario()
        finally:
            await main.on_shutdown(h.app)

    return asyncio.run(go())


# --- capture of each kind with the Hapus button (30.1, 33.2) ---

VOICE = {"voice": {"file_id": "voice1", "file_unique_id": "u", "duration": 3}}
PHOTO = {"photo": [{"file_id": "photo1", "file_unique_id": "pu", "width": 10, "height": 10}]}
FORWARD = {
    "text": "pesan teruskan",
    "forward_origin": {"type": "hidden_user", "date": int(time.time()), "sender_user_name": "X"},
}


@pytest.mark.parametrize(
    "mid,kind,send",
    [
        (1, "text", lambda h, mid: h.send("catatan biasa", mid)),
        (2, "forward", lambda h, mid: h.send_raw(mid, **FORWARD)),
        (3, "link", lambda h, mid: h.send("lihat https://example.com/a", mid)),
        (4, "voice", lambda h, mid: h.send_raw(mid, **VOICE)),
        (5, "photo", lambda h, mid: h.send_raw(mid, **PHOTO)),
    ],
)
def test_each_capture_kind_is_saved_and_hapus_deletes_it(h, mid, kind, send):
    out = send(h, mid)
    assert out, "the bot must answer"
    row = h.captured(mid)
    assert row is not None and row.kind == kind
    assert len(h.notes()) == 1
    assert h.has_button(f"del:{mid}")

    h.tap(f"del:{mid}")  # asks for confirmation first
    assert h.captured(mid).deleted_at is None
    h.tap(f"dy:{mid}")
    assert h.captured(mid).deleted_at is not None
    assert h.notes() == []
    assert any(e == "answerCallbackQuery" for e, _ in h.api)


# --- natural follow-up with a note forced through /catat (20.2, 20.3) ---


def test_followup_flow_with_note_forced_through_catat(h):
    h.send("/ask apa itu ERD", 10)
    assert h.router.calls == ["ask"]

    out = h.send("terus bedanya apa?", 11)
    assert any(FOLLOWUP_ANSWER in t for t in out)
    assert h.captured(11) is None

    out = h.send("/catat ini harus jadi catatan", 12)
    assert h.captured(12) is not None
    assert len(h.notes()) == 1
    assert any("Tersimpan" in t for t in out)
    assert h.router.calls == ["ask", "rewrite", "answer"]  # /catat asked nothing

    session = h.store.get_ask_session(datetime.now(main.LOCAL_TZ), h.settings.followup_idle_minutes)
    assert session is not None and len(h.store.get_turns(session.session_id)) == 2

    h.send("/selesai", 13)
    h.send("catatan setelah selesai", 14)
    assert h.captured(14) is not None
    assert h.router.calls == ["ask", "rewrite", "answer"]


# --- /routine create, list, pause, run and delete (27.1, 33.3) ---


def test_routine_create_list_pause_run_and_delete(h):
    async def scenario():
        out = await h.asend("/routine baru tiap hari jam 09:00 WITA ingatkan minum obat", 20)
        assert any("Draf rutinitas" in t for t in out)
        (draft_id,) = h.draft_ids()
        await h.atap(f"rd:s:{draft_id}")

        mine = [r for r in h.routines().values() if r.kind == "reminder"]
        assert len(mine) == 1
        routine = mine[0]

        out = await h.asend("/routine", 21)
        assert any(routine.name in t for t in out)

        await h.atap(f"rt:p:{routine.id}")
        paused = h.app.bot_data["routine_repo"].get_routine(routine.id)
        assert paused.status == "paused" and paused.next_run_at is None

        await h.atap(f"rt:r:{routine.id}")
        answers = [d.get("text") for e, d in h.api if e == "answerCallbackQuery"]
        assert texts.ROUTINE_RUN_STARTED in answers
        await h.app.bot_data["routine_runner"].drain()
        assert h.sent_with("minum obat")
        # A manual run leaves the routine as it was.
        after = h.app.bot_data["routine_repo"].get_routine(routine.id)
        assert after.status == "paused" and after.next_run_at is None

        await h.atap(f"rt:d:{routine.id}")
        await h.atap(f"rt:dy:{routine.id}")
        assert h.app.bot_data["routine_repo"].get_routine(routine.id) is None
        out = await h.asend("/routine", 22)
        assert not any(routine.name in t for t in out)

    run_phase(h, scenario)


# --- restart keeps routines and fires a due one once (33.7) ---

START = datetime(2030, 1, 7, 0, 30, tzinfo=timezone.utc)  # Monday 08:30 WITA
DUE = datetime(2030, 1, 7, 1, 0, tzinfo=timezone.utc)  # 09:00 WITA


def test_restart_keeps_routines_and_fires_a_due_one_once(tmp_path, monkeypatch):
    clock = FakeClock(START)

    # Boot 1: create and save a daily 09:00 WITA reminder.
    first = WiringHarness(tmp_path, monkeypatch, clock)
    try:

        async def create():
            await first.asend("/routine baru tiap hari jam 09:00 WITA ingatkan minum obat", 30)
            (draft_id,) = first.draft_ids()
            await first.atap(f"rd:s:{draft_id}")
            assert first.sent_with("<b>Minum obat</b>\nminum obat") == []

        run_phase(first, create)
        assert len([r for r in first.routines().values() if r.kind == "reminder"]) == 1
    finally:
        first.close()

    # Boot 2: the reminder is due. It must be sent exactly once, even after another tick.
    clock.set(DUE + timedelta(seconds=30))
    second = WiringHarness(tmp_path, monkeypatch, clock)
    try:

        async def fire():
            runner = second.app.bot_data["routine_runner"]
            await runner.drain()
            sent = second.sent_with("minum obat")
            await second.app.bot_data["routine_engine"].tick()
            await runner.drain()
            return sent, second.sent_with("minum obat")

        sent_after_start, sent_after_tick = run_phase(second, fire)
        assert len(sent_after_start) == 1 and len(sent_after_tick) == 1
        reminder = next(r for r in second.routines().values() if r.kind == "reminder")
        assert reminder.next_run_at == datetime(2030, 1, 8, 1, 0, tzinfo=timezone.utc)
        assert len(second.routines()) == 3  # reminder plus the two seeded routines
    finally:
        second.close()

    # Boot 3: nothing is sent again and nothing is lost.
    clock.advance(60)
    third = WiringHarness(tmp_path, monkeypatch, clock)
    try:

        async def quiet():
            await third.app.bot_data["routine_runner"].drain()
            return third.sent_with("minum obat")

        assert run_phase(third, quiet) == []
        assert len(third.routines()) == 3
    finally:
        third.close()


# --- seed behavior across two restarts (33.8) ---


def test_seed_runs_once_and_a_deleted_seed_stays_deleted(tmp_path, monkeypatch):
    clock = FakeClock(START)

    first = WiringHarness(tmp_path, monkeypatch, clock)
    try:

        async def seeded():
            routines = first.routines()
            assert set(routines) == {"Refresher pagi", "Brief pagi"}
            assert routines["Refresher pagi"].status == "active"
            assert routines["Brief pagi"].status == "paused"
            await first.atap(f"rt:d:{routines['Brief pagi'].id}")
            await first.atap(f"rt:dy:{routines['Brief pagi'].id}")

        run_phase(first, seeded)
        assert set(first.routines()) == {"Refresher pagi"}
    finally:
        first.close()

    for _ in range(2):  # two more restarts
        again = WiringHarness(tmp_path, monkeypatch, clock)
        try:

            async def nothing():
                return None

            run_phase(again, nothing)
            assert set(again.routines()) == {"Refresher pagi"}
            assert len(again.app.bot_data["routine_repo"].list_routines()) == 1
        finally:
            again.close()


# --- a non-allowlisted user is dropped (30.1) ---


def test_non_allowlisted_user_is_dropped_everywhere(h):
    h.api.clear()
    h.send("catatan orang lain", 40, user_id=OTHER_ID)
    h.send("/ask apa itu ERD", 41, user_id=OTHER_ID)
    h.send("/routine baru tiap hari jam 09:00 WITA ingatkan sesuatu", 42, user_id=OTHER_ID)
    h.send_raw(43, user_id=OTHER_ID, **VOICE)
    h.send_raw(44, user_id=OTHER_ID, **PHOTO)
    h.tap("rt:r:1", user_id=OTHER_ID)
    h.tap("del:40", user_id=OTHER_ID)

    assert h.api == []
    assert h.router.calls == []
    assert h.notes() == []
    assert h.app.bot_data["routine_repo"].list_routines() == []
    assert h.draft_ids() == []
    for mid in (40, 41, 42, 43, 44):
        assert h.captured(mid) is None
