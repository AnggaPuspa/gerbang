"""Example tests for the agent Telegram handlers (personal-agent task 9.1)."""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from app.agent import context as chat_context
from app.agent import copy, handlers, pending as pending_mod
from app.agent.config import AgentConfig
from app.agent.handlers import AG_PATTERN, agent_callback, agent_message, agent_photo, new_chat_command
from app.agent.llm import AgentTimeout, AgentUnavailable
from app.agent.runner import AgentRequest, AgentResult, PendingInfo
from app.agent.tools import Risk, Tool, ToolRegistry
from app.capture.service import CaptureService
from app.store import Store
from tests.conftest import FakeBot, FakeClock, FakeMessage, FakeQuery, assert_keyboard_ok

NOW = datetime(2025, 3, 4, 5, 6, tzinfo=timezone.utc)
SECRET = "RAHASIA-9f3a"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


class AgentBot(FakeBot):
    """FakeBot plus the two calls the handlers make for progress."""

    def __init__(self) -> None:
        super().__init__()
        self.actions: list[Any] = []
        self.drafts: list[str] = []

    async def send_chat_action(self, chat_id: int, action: Any, **kw: Any) -> bool:
        self.actions.append(action)
        return True

    async def send_message_draft(self, chat_id: int, draft_id: int, text: str, **kw: Any) -> bool:
        self.drafts.append(text)
        return True


class ScriptedRunner:
    """AgentRunner double: returns scripted results (the last one repeats) or raises."""

    def __init__(self, script: list[Any] | None = None) -> None:
        self.script = list(script or [AgentResult("Halo!")])
        self.requests: list[AgentRequest] = []
        self.images_seen: list[tuple[bytes, ...]] = []
        self.contexts: list[Any] = []
        self.status_lines: list[str] = []

    async def run(self, req: AgentRequest, ctx: Any) -> AgentResult:
        self.requests.append(req)
        self.images_seen.append(req.images)
        self.contexts.append(ctx)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        if req.on_status is not None:
            await req.on_status("🧠 Berpikir…")
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item


class Env:
    def __init__(self, tmp: str, *, streaming: bool = False) -> None:
        self.tmp = tmp
        self.store = Store(os.path.join(tmp, "bot.db"))
        self.notes_dir = os.path.join(tmp, "notes")
        os.makedirs(self.notes_dir)
        settings = SimpleNamespace(
            capture_audio_max_seconds=600,
            capture_audio_max_bytes=1,
            capture_image_max_bytes=1000,
            capture_link_max_chars=4000,
            allowed_user_id=1,
            ask_streaming_enabled=streaming,
        )
        self.service = CaptureService(
            self.store, self.notes_dir, settings, None, None, None, None, None
        )
        self.runner = ScriptedRunner()
        self.registry = ToolRegistry()
        self.tool_calls: list[dict] = []

        async def _delete(ctx: Any, args: dict) -> str:
            self.tool_calls.append(args)
            return f"Rutinitas <{args['id']}> dihapus & selesai"

        self.registry.register(
            Tool(
                name="routine_delete",
                description="hapus",
                schema={
                    "type": "object",
                    "properties": {"id": {"type": "integer"}},
                    "required": ["id"],
                },
                risk=Risk.DESTRUCTIVE,
                handler=_delete,
                status="x",
                describe=lambda a: f"Hapus <rutinitas> #{a['id']}",
                group="routine",
            )
        )
        self.agent = SimpleNamespace(
            runner=self.runner, config=AgentConfig(), registry=self.registry
        )
        self.bot = AgentBot()
        self.clock = FakeClock(NOW)
        self.bot_data: dict[str, Any] = {
            "store": self.store,
            "capture_service": self.service,
            "settings": settings,
            "agent": self.agent,
            "clock": self.clock,
            "routine_repo": SimpleNamespace(list_routines=lambda: []),
        }
        if streaming:
            self.bot_data["router"] = SimpleNamespace(chat_stream=lambda *a, **k: None)
        self.context = SimpleNamespace(
            application=SimpleNamespace(bot_data=self.bot_data, bot=self.bot),
            bot=self.bot,
            bot_data=self.bot_data,
        )

    def update(self, message: FakeMessage | None = None, query: FakeQuery | None = None) -> Any:
        return SimpleNamespace(
            effective_message=message,
            callback_query=query,
            effective_chat=SimpleNamespace(id=1),
        )

    def notes(self) -> list[str]:
        found = []
        for root, _dirs, files in os.walk(self.notes_dir):
            found.extend(os.path.join(root, f) for f in files)
        return found

    def turns(self) -> list[dict]:
        return chat_context.recent(self.store, self.clock.now(), 8, 12)

    def pending(self, args: dict | None = None, age: float = 0) -> str:
        return pending_mod.create(
            self.store,
            "routine_delete",
            args or {"id": 3},
            "Hapus <rutinitas> #3",
            self.clock.now() - timedelta(seconds=age),
        )


def with_env(fn=None, *, streaming: bool = False):
    def deco(f):
        def wrapper():
            with tempfile.TemporaryDirectory() as tmp:
                env = Env(tmp, streaming=streaming)
                try:
                    asyncio.run(f(env))
                finally:
                    env.store.close()

        wrapper.__name__ = f.__name__
        return wrapper

    return deco(fn) if fn is not None else deco


def photo_msg(file_id: str = "f1", caption: str | None = None, size: int | None = 200) -> FakeMessage:
    sizes = [
        SimpleNamespace(file_id="small", width=10, height=10, file_size=(50 if size != 5000 else 4000)),
        SimpleNamespace(file_id=file_id, width=100, height=100, file_size=size),
    ]
    return FakeMessage(None, caption=caption, photo=sizes, message_id=11)


def labels(markup: Any) -> list[list[str]]:
    return [[b.text for b in row] for row in markup.inline_keyboard]


def datas(markup: Any) -> list[list[str]]:
    return [[b.callback_data for b in row] for row in markup.inline_keyboard]


# ------------------------------------------------------------------ text
@with_env
async def test_text_answer_has_buttons_and_is_replied_as_html(env: Env):
    env.runner.script = [AgentResult("Halo **Budi**")]
    msg = FakeMessage("hai")
    await agent_message(env.update(msg), env.context)
    (reply,) = msg.replies
    assert reply.text == "Halo <b>Budi</b>"
    assert reply.parse_mode == "HTML"
    assert_keyboard_ok(reply.reply_markup)
    assert labels(reply.reply_markup) == [[copy.BTN_SAVE_MEMORY, copy.BTN_NEW_CHAT]]
    assert datas(reply.reply_markup) == [["ag:s", "ag:new"]]


@with_env
async def test_request_and_tool_context_shape(env: Env):
    await agent_message(env.update(FakeMessage("hai", chat_id=1)), env.context)
    req = env.runner.requests[0]
    assert req.text == "hai" and req.images == () and req.mode == "chat"
    ctx = env.runner.contexts[0]
    assert ctx.bot_data is env.bot_data and ctx.bot is env.bot
    assert ctx.chat_id == 1 and ctx.now == NOW and ctx.mode == "chat"


@with_env
async def test_context_is_stored_and_sent_with_the_next_message(env: Env):
    env.runner.script = [AgentResult("jawab satu"), AgentResult("jawab dua")]
    await agent_message(env.update(FakeMessage("tanya satu")), env.context)
    await agent_message(env.update(FakeMessage("tanya dua")), env.context)
    assert env.runner.requests[0].context == []
    assert env.runner.requests[1].context == [
        {"role": "user", "content": "tanya satu"},
        {"role": "assistant", "content": "jawab satu"},
    ]
    assert len(env.turns()) == 4


@with_env
async def test_lms_and_routine_buttons_only_when_used(env: Env):
    env.runner.script = [
        AgentResult("a"),
        AgentResult("b", used=frozenset({"lms"})),
        AgentResult("c", used=frozenset({"routine"})),
        AgentResult("d", used=frozenset({"lms", "routine", "memory"})),
    ]
    out = []
    for _ in range(4):
        msg = FakeMessage("x")
        await agent_message(env.update(msg), env.context)
        out.append(msg.replies[0].reply_markup)
    for mk in out:
        assert_keyboard_ok(mk)
    flat = [sum(datas(mk), []) for mk in out]
    assert flat[0] == ["ag:s", "ag:new"]
    assert flat[1] == ["ag:s", "ag:lms", "ag:new"]
    assert flat[2] == ["ag:s", "ag:rt", "ag:new"]
    assert flat[3] == ["ag:s", "ag:lms", "ag:rt", "ag:new"]
    assert all(len(row) <= 3 for mk in out for row in mk.inline_keyboard)
    assert [len(r) for r in out[3].inline_keyboard] == [3, 1]


@with_env
async def test_long_answer_splits_with_buttons_on_last_chunk_only(env: Env):
    answer = "\n\n".join(("kata " * 150).strip() for _ in range(20))
    assert len(answer) > 8000
    env.runner.script = [AgentResult(answer)]
    msg = FakeMessage("panjang")
    await agent_message(env.update(msg), env.context)
    assert len(msg.replies) > 1
    assert all(len(r.text) <= 4096 for r in msg.replies)
    assert all(getattr(r, "reply_markup", None) is None for r in msg.replies[:-1])
    assert_keyboard_ok(msg.replies[-1].reply_markup)


@with_env
async def test_empty_answer_gets_a_fallback_and_is_not_stored(env: Env):
    env.runner.script = [AgentResult("   ")]
    msg = FakeMessage("hmm")
    await agent_message(env.update(msg), env.context)
    assert [r.text for r in msg.replies] == [copy.EMPTY_ANSWER]
    assert env.turns() == []


@with_env
async def test_model_text_is_escaped_by_the_converter(env: Env):
    env.runner.script = [AgentResult("<script>x</script> & ok")]
    msg = FakeMessage("hai")
    await agent_message(env.update(msg), env.context)
    assert "<script>" not in msg.replies[0].text
    assert "&lt;script&gt;" in msg.replies[0].text


# ------------------------------------------------------------- errors
@with_env
async def test_busy_timeout_and_unknown_error_messages(env: Env):
    env.runner.script = [
        AgentUnavailable("x"),
        AgentTimeout("x"),
        RuntimeError(f"bocor {SECRET}"),
    ]
    texts = []
    for _ in range(3):
        msg = FakeMessage("hai")
        await agent_message(env.update(msg), env.context)
        assert len(msg.replies) == 1
        assert getattr(msg.replies[0], "reply_markup", None) is None
        texts.append(msg.replies[0].text)
    assert texts == [copy.AGENT_BUSY, copy.AGENT_TIMEOUT, copy.AGENT_BUSY]
    assert env.turns() == []


@with_env
async def test_typing_is_sent_and_every_task_is_cancelled(env: Env):
    await agent_message(env.update(FakeMessage("hai")), env.context)
    assert env.bot.actions and str(env.bot.actions[0]) == "typing"
    others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert others == []


@with_env
async def test_typing_task_is_cancelled_when_the_run_fails(env: Env):
    env.runner.script = [RuntimeError("boom")]
    await agent_message(env.update(FakeMessage("hai")), env.context)
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []


@with_env
async def test_typing_failure_is_ignored(env: Env):
    async def broken(*a: Any, **k: Any) -> None:
        raise RuntimeError("no chat action")

    env.bot.send_chat_action = broken  # type: ignore[method-assign]
    msg = FakeMessage("hai")
    await agent_message(env.update(msg), env.context)
    assert msg.replies[0].text == "Halo!"


@with_env(streaming=True)
async def test_status_callback_is_wired_to_the_draft_streamer(env: Env):
    msg = FakeMessage("hai", chat_id=1)
    await agent_message(env.update(msg), env.context)
    assert env.runner.requests[0].on_status is not None
    assert "🧠 Berpikir…" in env.bot.drafts


@with_env
async def test_no_status_callback_without_streamer(env: Env):
    await agent_message(env.update(FakeMessage("hai")), env.context)
    assert env.runner.requests[0].on_status is None


@with_env(streaming=True)
async def test_failing_draft_is_ignored(env: Env):
    async def broken(*a: Any, **k: Any) -> None:
        raise RuntimeError("no drafts")

    env.bot.send_message_draft = broken  # type: ignore[method-assign]
    msg = FakeMessage("hai", chat_id=1)
    await agent_message(env.update(msg), env.context)
    assert msg.replies[0].text == "Halo!"


# ---------------------------------------------------------- pending
@with_env
async def test_pending_confirmation_message_shape(env: Env):
    token = env.pending()
    info = PendingInfo(token, "routine_delete", "Hapus <rutinitas> & co", {"id": 3})
    env.runner.script = [AgentResult("x", pending=info)]
    msg = FakeMessage("hapus rutinitas 3")
    await agent_message(env.update(msg), env.context)
    (reply,) = msg.replies
    assert "&lt;rutinitas&gt; &amp; co" in reply.text
    assert "<rutinitas>" not in reply.text
    assert reply.parse_mode == "HTML"
    assert_keyboard_ok(reply.reply_markup)
    (row,) = reply.reply_markup.inline_keyboard
    assert [b.text for b in row] == [copy.BTN_CANCEL, copy.BTN_CONFIRM]
    assert [b.callback_data for b in row] == [f"ag:n:{token}", f"ag:y:{token}"]
    assert len(token) == 16
    # the request stays in history with the waiting status (session trace)
    user, waiting = env.turns()
    assert user["content"] == "hapus rutinitas 3"
    assert copy.CONFIRM_WAITING_CONTEXT in waiting["content"]
    assert "routine_delete menunggu_konfirmasi" in waiting["content"]


@with_env
async def test_yes_runs_the_tool_once_and_second_tap_is_expired(env: Env):
    token = env.pending({"id": 3})
    msg = FakeMessage("Konfirmasi", message_id=9)
    q = FakeQuery(f"ag:y:{token}", msg)
    await agent_callback(env.update(query=q), env.context)
    assert env.tool_calls == [{"id": 3}]
    assert len(q.answers) == 1
    assert msg.edits[-1]["text"] == "Rutinitas &lt;3&gt; dihapus &amp; selesai"
    assert msg.edits[-1].get("reply_markup") is None
    edits_before = len(msg.edits)

    q2 = FakeQuery(f"ag:y:{token}", msg)
    await agent_callback(env.update(query=q2), env.context)
    assert env.tool_calls == [{"id": 3}]
    assert q2.answers == [(copy.CONFIRM_EXPIRED, {})]
    assert len(msg.edits) == edits_before


@with_env
async def test_no_cancels_and_consumes_the_token(env: Env):
    token = env.pending()
    msg = FakeMessage("Konfirmasi", message_id=9)
    q = FakeQuery(f"ag:n:{token}", msg)
    await agent_callback(env.update(query=q), env.context)
    assert msg.edits[-1]["text"] == copy.CONFIRM_CANCELLED
    assert len(q.answers) == 1
    q2 = FakeQuery(f"ag:y:{token}", msg)
    await agent_callback(env.update(query=q2), env.context)
    assert env.tool_calls == []
    assert q2.answers == [(copy.CONFIRM_EXPIRED, {})]


@with_env
async def test_expired_token_toast_changes_nothing(env: Env):
    token = env.pending(age=11 * 60)
    msg = FakeMessage("Konfirmasi", message_id=9)
    q = FakeQuery(f"ag:y:{token}", msg)
    await agent_callback(env.update(query=q), env.context)
    assert q.answers == [(copy.CONFIRM_EXPIRED, {})]
    assert msg.edits == [] and env.tool_calls == []


@with_env
async def test_unknown_and_malformed_callbacks_are_toasts(env: Env):
    for data in ("ag:y:zzzzzzzzzzzzzzzz", "ag:y:!", "ag:n:", "ag:what", "ag:"):
        msg = FakeMessage("x")
        q = FakeQuery(data, msg)
        await agent_callback(env.update(query=q), env.context)
        assert len(q.answers) == 1 and q.answers[0][0]
        assert msg.edits == []
    assert env.tool_calls == []


# -------------------------------------------------------- save to memory
@with_env
async def test_save_button_creates_a_note_and_a_stale_tap_changes_nothing(env: Env):
    msg = FakeMessage("Jawaban yang layak disimpan", message_id=77)
    q = FakeQuery("ag:s", msg)
    await agent_callback(env.update(query=q), env.context)
    assert q.answers == [(copy.SAVE_DONE, {})]
    (path,) = env.notes()
    with open(path, encoding="utf-8") as fh:
        body = fh.read()
    assert "Jawaban yang layak disimpan" in body and "source: agent" in body
    assert {"reply_markup": None} in msg.edits
    (reply,) = msg.replies
    assert reply.text.startswith("<code>notes/") and reply.text.endswith("</code>")
    assert reply.parse_mode == "HTML"

    # the same message tapped again: nothing new is saved
    q2 = FakeQuery("ag:s", msg)
    await agent_callback(env.update(query=q2), env.context)
    assert q2.answers == [(copy.SAVE_ALREADY, {})]
    assert len(env.notes()) == 1

    # a message with no text at all is stale
    empty = FakeMessage(None, message_id=78)
    q3 = FakeQuery("ag:s", empty)
    await agent_callback(env.update(query=q3), env.context)
    assert q3.answers == [(copy.SAVE_STALE, {})]
    assert empty.edits == [] and empty.replies == [] and len(env.notes()) == 1


@with_env
async def test_save_uses_the_caption_of_a_media_message(env: Env):
    msg = FakeMessage(None, caption="isi dari caption", message_id=79)
    q = FakeQuery("ag:s", msg)
    await agent_callback(env.update(query=q), env.context)
    assert len(env.notes()) == 1


# ---------------------------------------------------------------- new chat
@with_env
async def test_baru_command_resets_the_context(env: Env):
    await agent_message(env.update(FakeMessage("hai")), env.context)
    assert env.turns()
    msg = FakeMessage("/baru")
    await new_chat_command(env.update(msg), env.context)
    assert [r.text for r in msg.replies] == [copy.NEW_CHAT_STARTED]
    assert env.turns() == []


@with_env
async def test_new_chat_button_resets_and_answers_once(env: Env):
    await agent_message(env.update(FakeMessage("hai")), env.context)
    msg = FakeMessage("Jawaban", message_id=5)
    q = FakeQuery("ag:new", msg)
    await agent_callback(env.update(query=q), env.context)
    assert q.answers == [(copy.NEW_CHAT_STARTED, {})]
    assert env.turns() == [] and msg.edits == []


# -------------------------------------------------------------- hub buttons
@with_env
async def test_lms_button_sends_a_new_hub_message_and_keeps_the_answer(env: Env):
    msg = FakeMessage("Jawaban", message_id=5)
    q = FakeQuery("ag:lms", msg)
    await agent_callback(env.update(query=q), env.context)
    assert len(q.answers) == 1
    assert len(msg.replies) == 1 and msg.edits == []


@with_env
async def test_routine_button_sends_the_routine_list_as_a_new_message(env: Env):
    msg = FakeMessage("Jawaban", message_id=5)
    q = FakeQuery("ag:rt", msg)
    await agent_callback(env.update(query=q), env.context)
    assert q.answers == [(None, {})]
    assert len(msg.replies) == 1 and msg.edits == []
    assert_keyboard_ok(msg.replies[0].reply_markup)


# ----------------------------------------------------------------- photo
@with_env
async def test_photo_flow_passes_bytes_and_never_saves_a_note(env: Env):
    env.bot.files["f1"] = JPEG
    env.runner.script = [AgentResult("Itu kucing.")]
    msg = photo_msg(caption="ini apa?")
    await agent_photo(env.update(msg), env.context)
    assert env.runner.images_seen == [(JPEG,)]
    req = env.runner.requests[0]
    assert req.text == "ini apa?" and req.mime == "image/jpeg"
    assert req.images == ()  # released after the call
    assert env.notes() == []
    (reply,) = msg.replies
    assert reply.text == "Itu kucing."
    assert_keyboard_ok(reply.reply_markup)
    assert labels(reply.reply_markup) == [[copy.BTN_SAVE_NOTE], [copy.BTN_NEW_CHAT]]
    assert datas(reply.reply_markup) == [["ag:s"], ["ag:new"]]
    assert env.turns() == [
        {"role": "user", "content": "[gambar] ini apa?"},
        {"role": "assistant", "content": "Itu kucing."},
    ]
    assert env.bot.calls[0][1]["file_id"] == "f1"  # largest size chosen


@with_env
async def test_photo_without_caption_uses_the_default_question(env: Env):
    env.bot.files["f1"] = JPEG
    await agent_photo(env.update(photo_msg()), env.context)
    assert env.runner.requests[0].text == "Apa isi gambar ini? Jelaskan singkat."
    assert env.turns()[0]["content"] == "[gambar]"


@with_env
async def test_image_document_uses_its_mime_type(env: Env):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 40
    env.bot.files["d1"] = png
    doc = SimpleNamespace(file_id="d1", mime_type="image/png", file_size=len(png))
    msg = FakeMessage(None, document=doc, caption="lihat")
    await agent_photo(env.update(msg), env.context)
    assert env.runner.requests[0].mime == "image/png"
    assert env.runner.images_seen == [(png,)]


@with_env
async def test_photo_download_failure_says_so_and_saves_nothing(env: Env):
    env.bot.fail_next = RuntimeError(f"net {SECRET}")
    msg = photo_msg()
    await agent_photo(env.update(msg), env.context)
    assert [r.text for r in msg.replies] == [copy.IMAGE_DOWNLOAD_FAILED]
    assert env.runner.requests == [] and env.notes() == []


@with_env
async def test_photo_too_big_by_metadata_or_after_download(env: Env):
    msg = photo_msg(size=5000)  # over capture_image_max_bytes=1000
    await agent_photo(env.update(msg), env.context)
    assert [r.text for r in msg.replies] == [copy.IMAGE_TOO_BIG]
    env.bot.files["f1"] = b"0" * 2000
    msg2 = photo_msg(size=None)
    await agent_photo(env.update(msg2), env.context)
    assert [r.text for r in msg2.replies] == [copy.IMAGE_TOO_BIG]
    assert env.runner.requests == [] and env.notes() == []


@with_env
async def test_unsupported_document_is_refused(env: Env):
    doc = SimpleNamespace(file_id="d1", mime_type="application/pdf", file_size=10)
    msg = FakeMessage(None, document=doc)
    await agent_photo(env.update(msg), env.context)
    assert [r.text for r in msg.replies] == [copy.IMAGE_UNSUPPORTED]
    assert env.runner.requests == []


@with_env
async def test_photo_without_vision_provider_gets_one_line_and_no_note(env: Env):
    env.bot.files["f1"] = JPEG
    env.runner.script = [AgentUnavailable("no vision")]
    msg = photo_msg(caption="tolong")
    await agent_photo(env.update(msg), env.context)
    assert [r.text for r in msg.replies] == [copy.IMAGE_UNAVAILABLE]
    assert env.notes() == [] and env.turns() == []
    assert env.runner.requests[0].images == ()


# ------------------------------------------------------------------ logs
@with_env
async def test_nothing_sensitive_is_logged(env: Env, caplog=None):
    import logging as _l

    handler_records: list[_l.LogRecord] = []

    class Grab(_l.Handler):
        def emit(self, record: _l.LogRecord) -> None:
            handler_records.append(record)

    grab = Grab(level=_l.DEBUG)
    root = _l.getLogger()
    old_level = root.level
    root.addHandler(grab)
    root.setLevel(_l.DEBUG)
    try:
        env.bot.files["f1"] = JPEG
        env.runner.script = [
            AgentResult(f"jawaban {SECRET}"),
            RuntimeError(f"gagal {SECRET}"),
            AgentUnavailable(SECRET),
            AgentTimeout(SECRET),
        ]
        await agent_message(env.update(FakeMessage(f"tanya {SECRET}")), env.context)
        await agent_message(env.update(FakeMessage(f"tanya {SECRET}")), env.context)
        await agent_message(env.update(FakeMessage(f"tanya {SECRET}")), env.context)
        await agent_message(env.update(FakeMessage(f"tanya {SECRET}")), env.context)
        await agent_photo(env.update(photo_msg(caption=SECRET)), env.context)
        token = env.pending({"id": 3})
        await agent_callback(
            env.update(query=FakeQuery(f"ag:y:{token}", FakeMessage("k", message_id=9))), env.context
        )
        await agent_callback(
            env.update(query=FakeQuery("ag:s", FakeMessage(f"simpan {SECRET}", message_id=50))),
            env.context,
        )
    finally:
        root.removeHandler(grab)
        root.setLevel(old_level)
    rendered = "\n".join(r.getMessage() for r in handler_records)
    assert SECRET not in rendered
    assert "dihapus" not in rendered and "Rutinitas" not in rendered


# --------------------------------------------------------------- constants
def test_pattern_and_callback_data_are_short_ascii():
    assert AG_PATTERN == r"^ag:"
    token = "A" * 16
    for data in ("ag:s", "ag:new", "ag:lms", "ag:rt", f"ag:y:{token}", f"ag:n:{token}"):
        assert data.isascii() and len(data.encode()) <= 64 and data.startswith("ag:")
    assert handlers.confirm_keyboard(token) is not None


def test_answer_keyboards_follow_the_layout_rules():
    for used in (frozenset(), frozenset({"lms"}), frozenset({"routine"}), frozenset({"lms", "routine"})):
        assert_keyboard_ok(handlers.answer_keyboard(used))
    assert_keyboard_ok(handlers.answer_keyboard(frozenset(), photo=True))
    assert_keyboard_ok(handlers.confirm_keyboard("T" * 16))
