"""Shared test configuration and fakes for the daily-capture spec.

Importing nothing from Telegram or the network: every external dependency of the new
modules (clock, bot, transcriber, vision, router, DNS resolver, HTTP) has a fake here.
"""
from __future__ import annotations

import os

# The suite's fixtures use a fixed UTC+8 zone, the Indonesian catalog and course-label rules, and a
# bank named "personal". Pin them before any ``app`` import reads the environment.
# tests/test_generalization_defaults.py covers the generic defaults in a clean subprocess.
os.environ["GERBANG_TIMEZONE"] = "Asia/Makassar"
os.environ["GERBANG_COURSE_LABEL_PRESET"] = "id"
os.environ["GERBANG_BANK_PROFILE"] = "personal"
# Most assertions use the Indonesian catalog; tests/test_i18n*.py cover English.
os.environ["GERBANG_LANG"] = "id"

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable

import httpx
from hypothesis import HealthCheck, settings

settings.register_profile(
    "default",
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("default")


class FakeClock:
    """Manually advanced clock returning timezone-aware UTC instants."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def set(self, value: datetime) -> None:
        self._now = value

    def advance(self, seconds: float = 0, **kwargs: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds, **kwargs)
        return self._now


class FakeBot:
    """Records every Telegram call. Set `fail_next` to an exception to raise once."""

    def __init__(self, first_id: int = 1000) -> None:
        self.next_id = first_id
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sent: list[SimpleNamespace] = []
        self.fail_next: Exception | None = None
        self.files: dict[str, bytes] = {}

    def _record(self, name: str, **kw: Any) -> None:
        self.calls.append((name, kw))
        if self.fail_next is not None:
            err, self.fail_next = self.fail_next, None
            raise err

    async def send_message(self, chat_id: int, text: str, **kw: Any) -> SimpleNamespace:
        self._record("send_message", chat_id=chat_id, text=text, **kw)
        self.next_id += 1
        msg = SimpleNamespace(message_id=self.next_id, chat_id=chat_id, text=text, **kw)
        self.sent.append(msg)
        return msg

    async def edit_message_text(self, text: str, chat_id: int | None = None,
                                message_id: int | None = None, **kw: Any) -> bool:
        self._record("edit_message_text", text=text, chat_id=chat_id, message_id=message_id, **kw)
        return True

    async def edit_message_reply_markup(self, chat_id: int | None = None,
                                        message_id: int | None = None,
                                        reply_markup: Any = None, **kw: Any) -> bool:
        self._record("edit_message_reply_markup", chat_id=chat_id, message_id=message_id,
                     reply_markup=reply_markup, **kw)
        return True

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        self._record("delete_message", chat_id=chat_id, message_id=message_id)
        return True

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None,
                                    **kw: Any) -> bool:
        self._record("answer_callback_query", callback_query_id=callback_query_id, text=text, **kw)
        return True

    async def get_file(self, file_id: str) -> SimpleNamespace:
        self._record("get_file", file_id=file_id)
        data = self.files.get(file_id, b"")

        async def download_as_bytearray(*a: Any, **k: Any) -> bytearray:
            return bytearray(data)

        return SimpleNamespace(file_id=file_id, file_path=f"files/{file_id}",
                               file_size=len(data), download_as_bytearray=download_as_bytearray)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


class FakeMessage:
    """Telegram-message stand-in. `replies` records everything sent through reply_text."""

    def __init__(self, text: str | None = None, *, message_id: int = 1, chat_id: int = 1,
                 reply_to: Any = None, caption: str | None = None, forward: bool = False,
                 voice: Any = None, audio: Any = None, photo: Any = None, document: Any = None,
                 first_reply_id: int = 5000) -> None:
        self.text = text
        self.caption = caption
        self.message_id = message_id
        self.chat_id = chat_id
        self.reply_to_message = (
            SimpleNamespace(message_id=reply_to) if isinstance(reply_to, int) else reply_to
        )
        self.forward_origin = SimpleNamespace() if forward else None
        self.voice, self.audio, self.photo, self.document = voice, audio, photo, document
        self.replies: list[SimpleNamespace] = []
        self.edits: list[dict[str, Any]] = []
        self._next_reply_id = first_reply_id

    async def reply_text(self, text: str, **kw: Any) -> "FakeMessage":
        sent = FakeMessage(text, message_id=self._next_reply_id, chat_id=self.chat_id)
        self._next_reply_id += 1
        self.replies.append(SimpleNamespace(text=text, message_id=sent.message_id, **kw))
        return sent

    async def edit_text(self, text: str, **kw: Any) -> "FakeMessage":
        self.edits.append({"text": text, **kw})
        self.text = text
        return self

    async def edit_reply_markup(self, reply_markup: Any = None) -> "FakeMessage":
        self.edits.append({"reply_markup": reply_markup})
        return self


class FakeQuery:
    """Callback-query stand-in recording answer() and edits."""

    def __init__(self, data: str, message: FakeMessage | None = None, *, query_id: str = "q1") -> None:
        self.id = query_id
        self.data = data
        self.message = message or FakeMessage(message_id=1)
        self.answers: list[tuple[str | None, dict[str, Any]]] = []

    async def answer(self, text: str | None = None, **kw: Any) -> None:
        self.answers.append((text, kw))

    async def edit_message_text(self, text: str, **kw: Any) -> None:
        await self.message.edit_text(text, **kw)

    async def edit_message_reply_markup(self, reply_markup: Any = None) -> None:
        await self.message.edit_reply_markup(reply_markup)


class FakeTranscriber:
    """Implements the Transcriber protocol; returns `text` or raises `error`."""

    def __init__(self, text: str = "halo dunia", *, configured: bool = True,
                 error: Exception | None = None) -> None:
        self._configured = configured
        self.text = text
        self.error = error
        self.calls: list[dict[str, Any]] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def transcribe(self, audio: bytes | bytearray, *, filename: str, content_type: str) -> str:
        self.calls.append({"size": len(audio), "filename": filename, "content_type": content_type})
        if self.error is not None:
            raise self.error
        return self.text


class FakeVision:
    """Implements the VisionReader protocol; returns a fixed description and visible text."""

    def __init__(self, description: str = "sebuah gambar", visible_text: str = "", *,
                 configured: bool = True, error: Exception | None = None) -> None:
        self._configured = configured
        self.description = description
        self.visible_text = visible_text
        self.error = error
        self.calls: list[dict[str, Any]] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def read(self, image: bytes | bytearray, *, mime: str, caption: str | None) -> Any:
        self.calls.append({"size": len(image), "mime": mime, "caption": caption})
        if self.error is not None:
            raise self.error
        return SimpleNamespace(description=self.description, visible_text=self.visible_text)


class FakeRouter:
    """Scripted Router: `replies` are consumed in order (the last one repeats).

    An item that is an Exception instance is raised instead of returned.
    """

    def __init__(self, replies: list[Any] | str | None = None, *, configured: bool = True) -> None:
        if replies is None:
            replies = ["ok"]
        elif isinstance(replies, str):
            replies = [replies]
        self.replies = list(replies)
        self._configured = configured
        self.calls: list[dict[str, Any]] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def chat(self, messages: list[dict[str, Any]], **kw: Any) -> SimpleNamespace:
        self.calls.append({"messages": messages, **kw})
        item = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(text=item, model="fake/model")


class FakeResolver:
    """Resolver protocol: maps host to a list of IP strings; unknown hosts raise OSError."""

    def __init__(self, table: dict[str, list[str]] | None = None) -> None:
        self.table = dict(table or {})
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        try:
            return list(self.table[host])
        except KeyError:
            raise OSError(f"cannot resolve {host}") from None


@dataclass
class RecordingTransport:
    """An httpx.MockTransport that records every request it receives."""

    handler: Callable[[httpx.Request], httpx.Response]
    requests: list[httpx.Request] = field(default_factory=list)
    transport: httpx.MockTransport = field(init=False)

    def __post_init__(self) -> None:
        def _wrapped(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.handler(request)

        self.transport = httpx.MockTransport(_wrapped)


def make_mock_transport(
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    *, status: int = 200, json: Any = None, content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> RecordingTransport:
    """Build a recording MockTransport. Without a handler every request gets one fixed response."""
    if handler is None:
        def handler(request: httpx.Request) -> httpx.Response:  # noqa: E306
            if content is not None:
                return httpx.Response(status, content=content, headers=headers)
            return httpx.Response(status, json=json if json is not None else {}, headers=headers)

    return RecordingTransport(handler)


# --- telegram-ui-overhaul: reusable keyboard assertion ---------------------------------
def assert_keyboard_ok(markup: Any) -> None:
    """Assert an InlineKeyboardMarkup obeys the layout rules (Requirements 11.2, 13.2, 13.6).

    Every row has at most 3 buttons; every button has ASCII callback_data of 1..64 bytes or
    copy_text; a label is at most 20 characters (24 when alone in its row); at most one
    button in the keyboard has style "primary"; style is None, primary, success or danger.
    """
    primaries = 0
    for row in markup.inline_keyboard:
        assert 1 <= len(row) <= 3, f"row has {len(row)} buttons"
        limit = 24 if len(row) == 1 else 20
        for b in row:
            assert 1 <= len(b.text) <= limit, f"label {b.text!r} is {len(b.text)} chars (limit {limit})"
            if b.callback_data is not None:
                assert b.callback_data.isascii(), f"non-ASCII callback_data {b.callback_data!r}"
                assert 1 <= len(b.callback_data.encode("ascii")) <= 64, "callback_data not 1..64 bytes"
            else:
                assert b.copy_text is not None, f"button {b.text!r} has neither callback_data nor copy_text"
            style = getattr(b, "style", None)
            assert style in (None, "primary", "success", "danger"), f"bad style {style!r}"
            if style == "primary":
                primaries += 1
    assert primaries <= 1, f"{primaries} primary buttons in one keyboard"


import pytest as _pytest_registry


@_pytest_registry.fixture(autouse=True)
def _restore_prompt_handlers():
    """Tests may clear the shared prompt-handler registry; undo that after each test."""
    from app.ui import prompts

    saved = dict(prompts._HANDLERS)
    yield
    prompts._HANDLERS.clear()
    prompts._HANDLERS.update(saved)
