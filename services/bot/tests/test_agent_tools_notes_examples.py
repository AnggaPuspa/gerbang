"""Example tests for the agent note tool (personal-agent task 5.3)."""
from __future__ import annotations

import asyncio
import os
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.agent import tools_notes
from app.agent.tools import Risk, ToolContext
from app.agent.tools_notes import (
    AGENT_ID_BASE,
    NOTE_MAX_CHARS,
    build_note_tools,
    save_agent_note,
)
from app.capture.delete import DeleteStatus, delete_capture
from app.capture.service import ST_SAVED, CaptureService
from app.capture.writer import build_frontmatter
from app.store import Store

WHEN = datetime(2025, 1, 2, 3, 4, tzinfo=timezone.utc)
SETTINGS = SimpleNamespace(
    capture_audio_max_seconds=600,
    capture_audio_max_bytes=1,
    capture_image_max_bytes=1,
    capture_link_max_chars=4000,
)


class Env:
    def __init__(self, tmp: str) -> None:
        self.store = Store(os.path.join(tmp, "bot.db"))
        self.notes_dir = os.path.join(tmp, "notes")
        os.makedirs(self.notes_dir)
        self.service = CaptureService(
            self.store, self.notes_dir, SETTINGS, None, None, None, None, None
        )
        self.bot_data = {"capture_service": self.service, "store": self.store}

    def ctx(self, now: datetime = WHEN) -> ToolContext:
        return ToolContext(self.bot_data, None, 7, now)

    def read(self, vault_path: str) -> str:
        rel = vault_path.removeprefix("notes/")
        with open(os.path.join(self.notes_dir, rel), encoding="utf-8") as fh:
            return fh.read()


def run(coro):
    return asyncio.run(coro)


def with_env(fn):
    def wrapper():
        with tempfile.TemporaryDirectory() as tmp:
            env = Env(tmp)
            try:
                fn(env)
            finally:
                env.store.close()

    wrapper.__name__ = fn.__name__
    return wrapper


def tool():
    (t,) = build_note_tools()
    return t


def test_tool_metadata():
    t = tool()
    assert t.name == "note_save"
    assert t.risk is Risk.WRITE
    assert t.group == "note"
    assert t.status == "📝 Menyimpan catatan…"
    assert t.schema["required"] == ["text"]


@with_env
def test_save_writes_agent_note_and_result(env):
    result = run(tool().handler(env.ctx(), {"text": "  beli buku  "}))
    assert result.startswith("Catatan tersimpan: notes/2025/beli-buku.md")
    assert "<" not in result
    path = result.removeprefix("Catatan tersimpan: ")
    content = env.read(path)
    assert "source: agent\n" in content
    assert "source: telegram" not in content
    assert "kind: text\n" in content
    assert content.endswith("\nbeli buku\n")


@with_env
def test_appears_in_last_and_undo_delete(env):
    result = run(tool().handler(env.ctx(), {"text": "catatan satu"}))
    path = result.removeprefix("Catatan tersimpan: ")
    last = env.store.last_captures(5)
    assert [c.rel_path for c in last] == [path]
    assert last[0].kind == "text"
    assert last[0].tg_message_id >= AGENT_ID_BASE
    assert env.store.latest_capture().tg_message_id == last[0].tg_message_id
    out = delete_capture(
        env.store, env.notes_dir, last[0].tg_message_id, WHEN + timedelta(minutes=1)
    )
    assert out.status is DeleteStatus.DELETED
    assert env.store.last_captures(5) == []
    assert not os.path.exists(os.path.join(env.notes_dir, path.removeprefix("notes/")))


@with_env
def test_ids_unique_and_not_telegram_range(env):
    a = run(save_agent_note(env.bot_data, "satu", WHEN))
    b = run(save_agent_note(env.bot_data, "satu", WHEN))  # same text and same time
    assert a.status == ST_SAVED and b.status == ST_SAVED
    assert a.path != b.path
    ids = [c.tg_message_id for c in env.store.last_captures(5)]
    assert len(set(ids)) == 2
    assert all(i >= AGENT_ID_BASE > 2**31 for i in ids)
    assert all(str(i).isdigit() for i in ids)  # delete callbacks need \d+


@with_env
def test_id_skips_existing_row(env):
    taken = AGENT_ID_BASE + int(WHEN.timestamp() * 1_000_000)
    tools_notes._last_id = 0
    env.store.insert_capture(taken, "notes/x.md", "text", "x", "2025-01-02T11:04:00+08:00")
    assert tools_notes.next_agent_note_id(WHEN, env.store) > taken


@with_env
def test_bounds_and_empty(env):
    t = tool()
    assert run(t.handler(env.ctx(), {"text": "   \n "})) == tools_notes.ERR_EMPTY
    assert run(t.handler(env.ctx(), {"text": "x" * (NOTE_MAX_CHARS + 1)})) == tools_notes.ERR_TOO_LONG
    assert env.store.last_captures(5) == []
    ok1 = run(t.handler(env.ctx(), {"text": "a"}))
    ok2 = run(t.handler(env.ctx(), {"text": "b" * NOTE_MAX_CHARS}))
    assert ok1.startswith("Catatan tersimpan: ") and ok2.startswith("Catatan tersimpan: ")
    # surrounding whitespace does not count toward the limit
    ok3 = run(t.handler(env.ctx(), {"text": "  " + "c" * NOTE_MAX_CHARS + "  "}))
    assert ok3.startswith("Catatan tersimpan: ")


@with_env
def test_save_agent_note_errors_and_missing_service(env):
    for bad in ("", "  "):
        try:
            run(save_agent_note(env.bot_data, bad, WHEN))
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")
    result = run(tool().handler(ToolContext({}, None, 7, WHEN), {"text": "x"}))
    assert result == tools_notes.ERR_NO_SERVICE


@with_env
def test_other_callers_keep_telegram_source(env):
    run(save_agent_note(env.bot_data, "dari agen", WHEN))
    out = run(env.service.save_text(12345, "dari telegram", WHEN))
    assert out.status == ST_SAVED
    content = env.read(out.path)
    assert "source: telegram\n" in content
    assert "source: agent" not in content
    # the override does not leak after the agent call
    assert build_frontmatter(1, WHEN, "text").startswith("---\nsource: telegram\n")


def test_frontmatter_default_exact():
    assert build_frontmatter(5, WHEN, "text") == (
        "---\nsource: telegram\ntg_message_id: 5\n"
        "captured_at: 2025-01-02T11:04:00+08:00\nkind: text\n"
        "tags: [telegram, capture]\n---\n"
    )
