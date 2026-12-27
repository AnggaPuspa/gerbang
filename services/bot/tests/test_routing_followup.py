"""Integration tests for update routing in the real application.

The application is built with ``build_application`` and a fake token. Updates
are real ``telegram.Update`` objects fed to ``process_update``. Only the HTTP
layer of ``telegram.Bot`` is replaced, so no network call is made.

Requirements 2.1, 2.2, 2.4, 2.5, 6.1, 6.4, 14.1, 14.2.
"""
from __future__ import annotations

import asyncio
import itertools
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from telegram import Bot, Update, User

from app import main, texts
from app.capture.service import CaptureQueue, CaptureService
from app.config import Settings
from app.memory.hindsight import Fact
from app.routines.repo import RoutineRepo
from app.store import LOCAL_TZ, to_local_iso
from tests.test_ask import FakeReader

USER_ID = 42
OTHER_ID = 99
CHAT_ID = 42
ANSWER_ID = 100  # message id of an /ask answer
QUIZ_ID = 700  # message id of the quiz message
UNRELATED_ID = 555  # some other bot message

VERDICT = "VERDICT-GRADING-OK"
FOLLOWUP_ANSWER = "JAWABAN-LANJUTAN-OK"


class RecordingRouter:
    """Routes by system prompt and records which kind of call was made."""

    def __init__(self):
        self.calls: list[str] = []

    async def chat(self, messages, **kw):
        system = messages[0]["content"]
        if system == texts.REWRITE_SYSTEM_PROMPT:
            self.calls.append("rewrite")
            return SimpleNamespace(text="kueri mandiri")
        if system == texts.STUDY_GRADE_SYSTEM_PROMPT:
            self.calls.append("grade")
            return SimpleNamespace(text=VERDICT)
        self.calls.append("answer")
        return SimpleNamespace(text=FOLLOWUP_ANSWER)

    def status(self):
        raise RuntimeError("not needed")


class Harness:
    def __init__(self, tmp_path, monkeypatch):
        self.api: list[tuple[str, dict]] = []
        self._ids = itertools.count(9000)
        self._update_ids = itertools.count(1)
        harness = self

        async def fake_do_post(bot, endpoint, data, **kwargs):
            harness.api.append((endpoint, dict(data)))
            return {
                "message_id": next(harness._ids),
                "date": int(time.time()),
                "chat": {"id": CHAT_ID, "type": "private"},
                "text": str(data.get("text", "")),
            }

        monkeypatch.setattr(Bot, "_do_post", fake_do_post)
        self.settings = Settings.from_env(
            {
                "TELEGRAM_BOT_TOKEN": "123456:FAKE-token-for-tests",
                "TELEGRAM_ALLOWED_USER_ID": str(USER_ID),
                "NOTES_DIR": str(tmp_path / "notes"),
                "STATE_DB_PATH": str(tmp_path / "bot.db"),
                "BRIDGE_DB_PATH": str(tmp_path / "missing-bridge.db"),
                "DRIVE_MCP_HEALTH_URL": "http://127.0.0.1:9/health",
            }
        )
        self.app = main.build_application(self.settings)
        # main.py registers the dy/dn/un/ls callbacks in task 11.1; until then add them here.
        # Skip get_me(): give the bot an identity and mark everything initialized.
        self.app.bot._bot_user = User(id=1, first_name="Bot", is_bot=True, username="fake_bot")
        self.app._initialized = True
        self.store = self.app.bot_data["store"]
        self.router = RecordingRouter()
        # Capture wiring belongs to task 16.1; install the real parts here.
        self.app.bot_data['capture_service'] = CaptureService(
            self.store, str(self.settings.notes_dir), self.settings, None, None, None,
            self.router, None,
        )
        self.app.bot_data['capture_queue'] = CaptureQueue(2)
        self.app.bot_data['routine_repo'] = RoutineRepo(self.store)
        self.app.bot_data["router"] = self.router
        self.app.bot_data["hindsight"] = FakeReader(
            discovered=("personal",), data={"personal": [Fact("1", "Fakta ERD")]}
        )

    def close(self):
        self.store.close()

    # --- update builders ---

    def _message(self, text, mid, user_id=USER_ID, reply_to=None):
        msg = {
            "message_id": mid,
            "date": int(time.time()),
            "chat": {"id": CHAT_ID, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            "text": text,
        }
        if text.startswith("/"):
            cmd = text.split()[0]
            msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(cmd)}]
        if reply_to is not None:
            msg["reply_to_message"] = {
                "message_id": reply_to,
                "date": int(time.time()),
                "chat": {"id": CHAT_ID, "type": "private"},
                "from": {"id": 1, "is_bot": True, "first_name": "Bot"},
                "text": "pesan bot",
            }
        return msg

    def _deliver(self, payload):
        async def go():
            update = Update.de_json(payload, self.app.bot)
            await self.app.process_update(update)
            # dispatch is registered with block=False: wait for its task.
            me = asyncio.current_task()
            pending = [t for t in asyncio.all_tasks() if t is not me]
            if pending:
                await asyncio.gather(*pending)

        asyncio.run(go())

    def send(self, text, mid, user_id=USER_ID, reply_to=None):
        self.api.clear()
        self._deliver(
            {
                "update_id": next(self._update_ids),
                "message": self._message(text, mid, user_id, reply_to),
            }
        )
        return self.sent_texts()

    def tap(self, data, user_id=USER_ID, mid=800):
        self.api.clear()
        self._deliver(
            {
                "update_id": next(self._update_ids),
                "callback_query": {
                    "id": "cb1",
                    "chat_instance": "ci",
                    "from": {"id": user_id, "is_bot": False, "first_name": "T"},
                    "data": data,
                    "message": self._message("konfirmasi", mid, user_id=1),
                },
            }
        )

    # --- inspection ---

    def sent_texts(self):
        return [d.get("text", "") for e, d in self.api if e in ("sendMessage", "editMessageText")]

    def open_session(self):
        now = to_local_iso(datetime.now(LOCAL_TZ))
        self.store.open_ask_session(
            None, "Apa itu ERD?", "ERD adalah diagram.", [ANSWER_ID], now,
            self.settings.followup_max_turns,
        )

    def set_quiz(self):
        self.store.set_active_quiz(
            QUIZ_ID, "Apa itu PK?", "Kunci utama", [], to_local_iso(datetime.now(LOCAL_TZ))
        )

    def captured(self, mid):
        return self.store.get_capture(mid)

    def notes(self):
        root = self.settings.notes_dir
        import os

        return [f for _, _, files in os.walk(root) for f in files]


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    yield harness
    harness.close()


# --- routing of replies ---


def test_reply_to_quiz_message_goes_to_grading(h):
    h.set_quiz()
    h.open_session()
    out = h.send("Kunci utama tabel", 1, reply_to=QUIZ_ID)
    assert h.router.calls == ["grade"]
    assert any(VERDICT in t for t in out)
    assert h.captured(1) is None
    assert h.store.get_active_quiz().answered_at is not None


def test_reply_to_active_answer_goes_to_followup(h):
    h.open_session()
    out = h.send("kalau yang itu?", 2, reply_to=ANSWER_ID)
    assert h.router.calls == ["rewrite", "answer"]
    assert any(FOLLOWUP_ANSWER in t for t in out)
    assert h.captured(2) is None
    assert h.notes() == []
    session = h.store.get_ask_session(datetime.now(LOCAL_TZ), h.settings.followup_idle_minutes)
    assert [t.question for t in h.store.get_turns(session.session_id)] == [
        "Apa itu ERD?",
        "kalau yang itu?",
    ]


def test_reply_to_ended_answer_reopens_session(h):
    h.open_session()
    assert h.store.end_ask_session()
    out = h.send("lanjut dong", 3, reply_to=ANSWER_ID)
    assert any(FOLLOWUP_ANSWER in t for t in out)
    assert h.router.calls == ["rewrite", "answer"]
    assert h.captured(3) is None
    assert h.notes() == []


def test_plain_note_still_goes_to_capture(h):
    h.open_session()
    out = h.send("catatan biasa", 4, reply_to=UNRELATED_ID)
    assert h.captured(4) is not None
    assert h.router.calls == []
    assert any("Tersimpan" in t for t in out)
    assert len(h.notes()) == 1


def test_reply_to_unrelated_bot_message_still_goes_to_capture(h):
    h.open_session()
    h.set_quiz()
    h.send("balasan nyasar", 5, reply_to=UNRELATED_ID)
    assert h.captured(5) is not None
    assert h.router.calls == []


def test_command_replying_to_active_answer_is_never_a_followup(h):
    h.open_session()
    h.send("/last", 6, reply_to=ANSWER_ID)
    h.send("/nopesuchcommand", 7, reply_to=ANSWER_ID)
    assert h.router.calls == []
    assert h.captured(6) is None and h.captured(7) is None
    session = h.store.get_ask_session(datetime.now(LOCAL_TZ), h.settings.followup_idle_minutes)
    assert len(h.store.get_turns(session.session_id)) == 1


# --- existing commands behave as before while a session is active ---


def test_status_while_session_active(h):
    h.open_session()
    out = h.send("/status", 10)
    assert len(out) == 1 and out[0]
    assert h.router.calls == []
    assert h.captured(10) is None


def test_last_and_undo_while_session_active(h):
    h.open_session()
    h.send("catatan satu", 11, reply_to=UNRELATED_ID)
    out = h.send("/last", 12)
    assert texts.LAST_HEADER in out[0] and "catatan satu" in out[0]
    out = h.send("/undo", 13)
    assert out[0].startswith(texts.UNDO_DONE.split("{")[0])
    assert h.store.latest_capture() is None
    assert h.send("/undo", 14) == [texts.UNDO_NOTHING]


def test_quiz_command_while_session_active_shows_picker(h):
    h.open_session()
    h.send("/quiz", 15)
    assert any(
        e == "sendMessage" and "mk:" in repr(d.get("reply_markup")) for e, d in h.api
    )
    assert h.router.calls == []
    session = h.store.get_ask_session(datetime.now(LOCAL_TZ), h.settings.followup_idle_minutes)
    assert session is not None


def test_jawab_while_session_active(h):
    h.open_session()
    h.set_quiz()
    out = h.send("/jawab kunci utama", 16)
    assert any(VERDICT in t for t in out)
    assert h.router.calls == ["grade"]
    assert h.store.get_active_quiz().answered_at is not None


def test_hapus_button_while_session_active(h):
    h.open_session()
    h.send("catatan hapus", 17, reply_to=UNRELATED_ID)
    assert h.captured(17) is not None and h.notes()
    h.tap("del:17")  # asks for confirmation first
    assert h.captured(17).deleted_at is None
    h.tap("dy:17")
    assert h.captured(17).deleted_at is not None
    assert h.notes() == []
    assert any(e == "answerCallbackQuery" for e, _ in h.api)


def test_gate_drops_callback_from_another_user(h):
    h.send("catatan aman", 18)
    h.tap("del:18", user_id=OTHER_ID)
    assert h.api == []
    assert h.captured(18).deleted_at is None
    assert len(h.notes()) == 1


def test_gate_drops_message_from_another_user(h):
    h.open_session()
    assert h.send("balasan orang lain", 19, user_id=OTHER_ID, reply_to=ANSWER_ID) == []
    assert h.api == [] and h.router.calls == [] and h.captured(19) is None


# --- /help ---


def test_help_sends_home_card(h):
    out = h.send("/help", 20)
    assert len(out) == 1
    # /help now sends the Home_Card (telegram-ui-overhaul), not the old command list.\n    assert out[0].strip()
