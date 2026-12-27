"""Example tests for Quiet_Mode in the capture path (spec task 9.3).

**Validates: Requirements 3.8, 12.2, 12.3, 12.4**
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app import texts
from app.ai.openrouter import AIUnavailable
from app.capture.handlers import catat_command, capture_text, deliver_outcome, start_capture
from app.capture.service import ST_ALREADY, ST_SAVED, CaptureOutcome
from app.ui import capture_ui
from app.ui.prompts import set_quiet
from tests.conftest import FakeBot, FakeMessage, FakeTranscriber
from tests.test_capture_flows import CHAT, WHEN, drain, env, voice_ref

SAVED, WORKING = capture_ui.REACT_SAVED, capture_ui.REACT_WORKING


class ReactBot(FakeBot):
    def __init__(self, error: Exception | None = None) -> None:
        super().__init__()
        self.error = error
        self.reactions: list[tuple[int, int, list[str]]] = []

    async def set_message_reaction(self, chat_id, message_id, reaction=None, **kw):
        self._record("set_message_reaction", chat_id=chat_id, message_id=message_id)
        self.reactions.append((chat_id, message_id, [r.emoji for r in reaction or []]))
        if self.error is not None:
            raise self.error
        return True


def quiet_env(on=True, bot=None, **kw):
    cm = env(bot=bot or ReactBot(), **kw)

    class Ctx:
        def __enter__(self):
            e = cm.__enter__()
            e.app.bot_data["store"] = e.store
            if on:
                set_quiet(e.store, True)
            return e

        def __exit__(self, *a):
            return cm.__exit__(*a)

    return Ctx()


def text_update(e, text, mid):
    msg = FakeMessage(text, message_id=mid, chat_id=CHAT)
    msg.date, msg.entities, msg.caption_entities = WHEN, [], []
    update = SimpleNamespace(effective_message=msg)
    context = SimpleNamespace(application=e.app, bot=e.bot)
    return update, context, msg


def voice(e, mid, **kw):
    return start_capture(
        e.app, chat_id=CHAT, message_id=mid, when=WHEN,
        progress_text=texts.CAPTURE_PROGRESS_VOICE,
        job=lambda: e.service.capture_voice(mid, voice_ref(), WHEN),
        reply_to_message_id=mid, retry=("voice", "voice1", None), **kw,
    )


async def run_voice(e, mid):
    started = await voice(e, mid)
    await drain(e.queue)
    return started


def test_text_quiet_only_reacts_saved():
    with quiet_env(transcriber=FakeTranscriber("x")) as e:
        update, context, msg = text_update(e, "catatan biasa", 10)
        asyncio.run(capture_text(update, context, "catatan biasa"))
        assert e.store.get_capture(10) is not None
        assert msg.replies == [] and e.bot.sent == []
        assert e.bot.names() == ["set_message_reaction"]
        assert e.bot.reactions == [(CHAT, 10, [SAVED])]


def test_forward_quiet_reacts_saved_only():
    with quiet_env() as e:
        update, context, msg = text_update(e, "fwd", 11)
        asyncio.run(capture_text(update, context, "fwd", is_forward=True))
        assert e.bot.sent == [] and e.bot.reactions == [(CHAT, 11, [SAVED])]


def test_voice_quiet_working_then_saved_without_messages():
    with quiet_env(transcriber=FakeTranscriber("halo dunia")) as e:
        assert asyncio.run(run_voice(e, 20)) is True
        assert e.store.get_capture(20) is not None
        assert e.bot.reactions == [(CHAT, 20, [WORKING]), (CHAT, 20, [SAVED])]
        assert e.bot.sent == []
        assert not any(n in ("send_message", "edit_message_text") for n in e.bot.names())
        assert e.repo.get_capture_retry(20) is None


def test_failure_still_replies_with_retry_button_and_record():
    with quiet_env(transcriber=FakeTranscriber(error=AIUnavailable("down"))) as e:
        asyncio.run(run_voice(e, 30))
        (reply,) = e.bot.sent
        assert reply.text == texts.CAPTURE_TRANSCRIBE_FAILED
        assert reply.reply_markup.inline_keyboard[0][0].callback_data == "cr:30"
        assert e.repo.get_capture_retry(30) is not None
        assert SAVED not in [r for _, _, rs in e.bot.reactions for r in rs]
        assert e.bot.reactions[-1] == (CHAT, 30, [])  # working reaction cleared


def test_already_saved_is_silent_on_second_capture():
    with quiet_env(transcriber=FakeTranscriber("halo")) as e:
        update, context, msg = text_update(e, "sekali", 40)
        asyncio.run(capture_text(update, context, "sekali"))
        asyncio.run(capture_text(update, context, "sekali"))
        assert msg.replies == [] and e.bot.sent == []
        assert [r for _, _, r in e.bot.reactions] == [[SAVED], [SAVED]]


def test_already_saved_outcome_sends_nothing_even_with_a_progress_id():
    bot = ReactBot()
    out = CaptureOutcome(ST_ALREADY, path="notes/a.md", message="Sudah.")
    sent = asyncio.run(deliver_outcome(bot, CHAT, 5, out, quiet=True))
    assert sent is None and bot.names() == ["set_message_reaction"]


def test_quiet_retry_path_deletes_leftover_progress_message():
    bot = ReactBot()
    out = CaptureOutcome(ST_SAVED, kind="voice", path="notes/a.md")
    asyncio.run(deliver_outcome(bot, CHAT, 5, out, progress_message_id=77, quiet=True))
    assert bot.names() == ["delete_message", "set_message_reaction"]


def test_in_flight_second_capture_stays_protected():
    from tests.test_capture_flows import GateTranscriber

    async def scenario(e):
        assert await voice(e, 50) is True
        assert await voice(e, 50) is False
        e.transcriber.gate.set()
        await drain(e.queue)

    with quiet_env(transcriber=GateTranscriber("halo")) as e:
        asyncio.run(scenario(e))
        assert e.bot.reactions == [(CHAT, 50, [WORKING]), (CHAT, 50, [SAVED])]
        assert e.bot.sent == []
        assert e.store.get_capture(50) is not None


def test_normal_mode_unchanged():
    with quiet_env(on=False, transcriber=FakeTranscriber("halo dunia")) as e:
        asyncio.run(run_voice(e, 60))
        assert e.bot.names() == ["send_message", "edit_message_text", "set_message_reaction"]
        assert e.bot.reactions == [(CHAT, 60, [SAVED])]
        update, context, msg = text_update(e, "biasa", 61)
        asyncio.run(capture_text(update, context, "biasa"))
        assert e.bot.names()[-2:] == ["send_message", "set_message_reaction"]


def test_reaction_failure_is_ignored():
    bot = ReactBot(error=RuntimeError("no reactions"))
    with quiet_env(bot=bot, transcriber=FakeTranscriber("halo dunia")) as e:
        asyncio.run(run_voice(e, 70))
        assert e.store.get_capture(70) is not None
        update, context, msg = text_update(e, "tetap tersimpan", 71)
        asyncio.run(capture_text(update, context, "tetap tersimpan"))
        assert e.store.get_capture(71) is not None
        assert msg.replies == [] and e.bot.sent == []


def test_catat_quiet_reacts_on_command_message_and_empty_shows_usage():
    with quiet_env() as e:
        update, context, msg = text_update(e, "/catat ide baru", 80)
        asyncio.run(catat_command(update, context))
        assert msg.replies == [] and e.bot.reactions == [(CHAT, 80, [SAVED])]
        assert e.store.get_capture(80) is not None
        update, context, msg = text_update(e, "/catat", 81)
        asyncio.run(catat_command(update, context))
        assert [r.text for r in msg.replies] == [texts.CATAT_USAGE]
