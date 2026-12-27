"""_confirm_yes sends a friendly sentence, attaches Buka for write/move, and records context."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

from app.agent import copy, pending as pending_mod
from app.agent.handlers import agent_callback
from app.agent.mcp_client import McpResult, McpTool
from app.agent.preview import PreviewService
from app.agent.tools_mcp import McpToolProvider
from tests.conftest import FakeMessage, FakeQuery
from tests.test_agent_handlers_examples import Env, with_env
from tests.test_preview_after_save import OK, URL, FakeMcp

OBJ = {"type": "object", "properties": {"path": {"type": "string"}, "from": {"type": "string"},
                                        "to": {"type": "string"}, "content": {"type": "string"},
                                        "overwrite": {"type": "boolean"}}}


class Client:
    def __init__(self, reply: str, is_error: bool = False) -> None:
        self.reply, self.is_error = reply, is_error
        self.calls: list[str] = []

    async def list_tools(self):
        return [
            McpTool("write_file", "d", OBJ, read_only=False, destructive=False),
            McpTool("delete_path", "d", OBJ, read_only=False, destructive=True),
            McpTool("move_path", "d", OBJ, read_only=False, destructive=True),
        ]

    async def call_tool(self, name, args, *, retry_on_network):
        self.calls.append(name)
        return McpResult(self.reply, self.is_error)


async def setup(env: Env, reply: str, *, is_error=False, preview=True):
    client = Client(reply, is_error)
    provider = McpToolProvider(client, ttl_seconds=60)
    await provider.refresh()
    for tool in await provider.tools():
        env.registry._tools.pop(tool.name, None)
        env.registry.register(tool)
    env.preview_mcp = FakeMcp()
    env.bot_data["preview"] = PreviewService(env.preview_mcp, enabled=preview, timeout=0.5)
    return client


async def tap(env: Env, tool: str, args: dict):
    token = pending_mod.create(env.store, tool, args, "x", env.clock.now())
    msg = FakeMessage("Konfirmasi", message_id=9)
    q = FakeQuery(f"ag:y:{token}", msg)
    await agent_callback(env.update(query=q), env.context)
    return token, msg, q


def final_text(msg):
    return [e for e in msg.edits if "text" in e][-1]["text"]


def markups(msg):
    return [e["reply_markup"] for e in msg.edits if e.get("reply_markup") is not None]


def stored(env: Env) -> str:
    return "\n".join(t["content"] for t in env.turns())


DELETE = json.dumps({"status": "deleted", "path": "bukti transfer/b.jpg", "type": "file", "size": 80841})


@with_env
async def test_delete_sends_friendly_text_not_json_and_no_button(env: Env):
    await setup(env, DELETE)
    _, msg, _ = await tap(env, "mcp_delete_path", {"path": "bukti transfer/b.jpg"})
    assert final_text(msg) == "Selesai, file <code>bukti transfer/b.jpg</code> (79 KB) sudah dihapus dari Drive."
    assert markups(msg) == [] and env.preview_mcp.calls == []
    assert msg.edits[-1].get("parse_mode") == "HTML" or msg.edits[0].get("parse_mode") == "HTML"


@with_env
async def test_context_records_the_success_without_urls(env: Env):
    await setup(env, DELETE)
    await tap(env, "mcp_delete_path", {"path": "bukti transfer/b.jpg"})
    turns = env.turns()
    assert turns[0] == {"role": "user", "content": copy.CONFIRM_CONTEXT_USER}
    assert turns[1]["role"] == "assistant"
    assert turns[1]["content"].startswith(
        "Aksi terkonfirmasi berhasil: file `bukti transfer/b.jpg` (79 KB) sudah dihapus dari Drive."
    )
    assert "- mcp_delete_path berhasil path=bukti transfer/b.jpg" in turns[1]["content"]


@with_env
async def test_write_attaches_button_once_without_extra_request(env: Env):
    await setup(env, json.dumps({"status": "overwritten", "path": "n/a.md", "size": 3}))
    _, msg, _ = await tap(env, "mcp_write_file", {"path": "n/a.md", "content": "x", "overwrite": True})
    assert "diperbarui di Drive" in final_text(msg)
    (markup,) = markups(msg)
    (row,) = markup.inline_keyboard
    assert len(row) == 1 and row[0].web_app.url == URL
    assert len(env.preview_mcp.calls) == 1
    assert URL not in stored(env)


@with_env
async def test_move_attaches_button_for_destination(env: Env):
    await setup(env, json.dumps({"status": "moved", "path": "arsip/a.pdf", "from": "t/a.pdf", "type": "file"}))
    _, msg, _ = await tap(env, "mcp_move_path", {"from": "t/a.pdf", "to": "arsip/a.pdf"})
    assert final_text(msg) == "Selesai, <code>t/a.pdf</code> sudah dipindahkan ke <code>arsip/a.pdf</code>."
    assert len(markups(msg)) == 1
    assert env.preview_mcp.calls[0]["path"] == "arsip/a.pdf"
    assert URL not in stored(env)


@with_env
async def test_no_button_for_unsupported_extension_folder_or_disabled(env: Env):
    await setup(env, json.dumps({"status": "moved", "path": "b/a.zip", "from": "t/a.zip", "type": "file"}))
    _, msg, _ = await tap(env, "mcp_move_path", {"from": "t/a.zip", "to": "b/a.zip"})
    assert markups(msg) == [] and env.preview_mcp.calls == []

    await setup(env, json.dumps({"status": "moved", "path": "b/dir.md", "from": "t/dir.md", "type": "directory"}))
    _, msg, _ = await tap(env, "mcp_move_path", {"from": "t/dir.md", "to": "b/dir.md"})
    assert markups(msg) == [] and env.preview_mcp.calls == []

    await setup(env, json.dumps({"status": "created", "path": "a.md"}), preview=False)
    _, msg, _ = await tap(env, "mcp_write_file", {"path": "a.md", "content": "x"})
    assert "dibuat di Drive" in final_text(msg) and markups(msg) == []


@with_env
async def test_failure_is_friendly_and_recorded(env: Env):
    await setup(env, "folder is not empty: x. Only empty folders can be deleted", is_error=True)
    _, msg, _ = await tap(env, "mcp_delete_path", {"path": "x"})
    text = final_text(msg)
    assert text.startswith("Gagal menghapus <code>x</code>: folder tidak kosong")
    assert "{" not in text and markups(msg) == []
    assert stored(env).count("Aksi terkonfirmasi gagal. Gagal menghapus `x`") == 1


@with_env
async def test_failed_move_gets_no_button(env: Env):
    await setup(env, "destination already exists: b.md", is_error=True)
    _, msg, _ = await tap(env, "mcp_move_path", {"from": "a.md", "to": "b.md"})
    assert "sudah ada" in final_text(msg) and markups(msg) == [] and env.preview_mcp.calls == []


@with_env
async def test_double_tap_and_expired_unchanged(env: Env):
    client = await setup(env, DELETE)
    token, msg, _ = await tap(env, "mcp_delete_path", {"path": "p"})
    before = (len(msg.edits), len(env.turns()))
    q2 = FakeQuery(f"ag:y:{token}", msg)
    await agent_callback(env.update(query=q2), env.context)
    assert q2.answers == [(copy.CONFIRM_EXPIRED, {})]
    assert (len(msg.edits), len(env.turns())) == before and client.calls == ["delete_path"]

    old = pending_mod.create(env.store, "mcp_delete_path", {"path": "p"}, "x",
                             env.clock.now() - timedelta(hours=5))
    q3 = FakeQuery(f"ag:y:{old}", msg)
    await agent_callback(env.update(query=q3), env.context)
    assert q3.answers == [(copy.CONFIRM_EXPIRED, {})] and client.calls == ["delete_path"]


@with_env
async def test_plain_tool_text_still_passes_through(env: Env):
    token = env.pending({"id": 3})
    msg = FakeMessage("Konfirmasi", message_id=9)
    await agent_callback(env.update(query=FakeQuery(f"ag:y:{token}", msg)), env.context)
    assert final_text(msg) == "Rutinitas &lt;3&gt; dihapus &amp; selesai"
    assert "Aksi terkonfirmasi berhasil: Rutinitas <3> dihapus & selesai" in stored(env)


def test_redaction_of_urls_in_stored_line():
    from app.agent.handlers import _remember_confirmed
    from app.agent.confirm_format import format_confirmed_result
    import tempfile, os
    from datetime import datetime, timezone
    from app.store import Store
    from app.agent import context as chat_context

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "b.db"))
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        shown = format_confirmed_result("lms_x", {}, f"Selesai {URL}")
        _remember_confirmed(store, shown, now)
        rows = chat_context.recent(store, now, 4, 12)
        assert URL not in json.dumps(rows) and rows
        store.close()
