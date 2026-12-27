"""Automatic preview button after drive_upload / note_save / mcp_write_file, and the delete rules."""
from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent.config import AgentConfig
from app.agent.llm import LlmReply, ToolCall
from app.agent.mcp_client import McpError, McpResult, McpTool
from app.agent.preview import PreviewService
from app.agent.prompts import chat_system_prompt
from app.agent.router import select_groups
from app.agent.runner import AgentRequest, AgentRunner
from app.agent.tools import Risk, ToolContext, ToolRegistry
from app.agent.tools_mcp import McpToolProvider
from app.agent.tools_notes import build_note_tools
from app.agent.tools_upload import build_upload_tools
from app.store import Store
from app.uploads.recent import RecentAttachments
from tests.upload_helpers import JPEG, FakeDrive, arun, settings, tool_ctx

LOCAL_TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 1, 5, 8, 30, tzinfo=LOCAL_TZ)
URL = "https://drive-mcp.example.id/p/AbCdEf0123456789xyz"
OK = json.dumps({"ok": True, "url": URL, "type": "", "filename": "x"})


class FakeMcp:
    def __init__(self, reply=None, exc=None, delay=0.0):
        self.reply = reply or McpResult(OK, False)
        self.exc, self.delay = exc, delay
        self.calls: list[dict] = []

    async def call_tool(self, name, args, *, retry_on_network):
        self.calls.append({"name": name, **args})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return self.reply


def service(mcp, enabled=True, timeout=0.5):
    return PreviewService(mcp, enabled=enabled, timeout=timeout)


# ------------------------------------------------------------ drive_upload

def upload_env(mcp, path, *, kind="document", mime="application/pdf", enabled=True, mode="chat"):
    d = FakeDrive()
    d.files["/file/bot/fid"] = JPEG
    d.upload_json = {"status": "created", "path": path, "requested_path": path,
                     "name": path.rsplit("/", 1)[-1], "size": 1}
    tool = build_upload_tools(d.uploader(), settings())[0]
    store = RecentAttachments(600)
    item = store.put(1, file_id="fid", kind=kind, mime=mime, name="", size=len(JPEG))
    bot_data = {"recent_attachments": store, "preview": service(mcp, enabled)}
    ctx = tool_ctx(d.bot(), bot_data, recent=item)
    ctx.mode = mode
    return tool, ctx


@pytest.mark.parametrize(
    "path,label",
    [
        ("dokumen/foto-ktp.jpg", "Buka Gambar"),
        ("courses/laporan.pdf", "Buka PDF"),
        ("courses/tugas.docx", "Buka Dokumen"),
        ("dokumen/data.csv", "Buka Tabel"),
        ("dokumen/catatan.md", "Buka Catatan"),
    ],
)
@arun
async def test_upload_attaches_button_from_server_path(path, label):
    mcp = FakeMcp()
    tool, ctx = upload_env(mcp, path)
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert out.startswith(f"Tersimpan di Drive: {path}")
    assert [c["path"] for c in mcp.calls] == [path]
    assert [b.label for b in ctx.preview_buttons] == [label]
    assert URL not in out and "AbCdEf" not in out and "Buka" not in out


@arun
async def test_upload_unsupported_extension_no_button_no_call():
    mcp = FakeMcp()
    tool, ctx = upload_env(mcp, "dokumen/arsip.zip")
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert out.startswith("Tersimpan di Drive: dokumen/arsip.zip")
    assert mcp.calls == [] and ctx.preview_buttons == []


@arun
async def test_upload_disabled_service_no_button_no_call():
    mcp = FakeMcp()
    tool, ctx = upload_env(mcp, "dokumen/a.pdf", enabled=False)
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert out.startswith("Tersimpan di Drive") and mcp.calls == [] and ctx.preview_buttons == []


@arun
async def test_upload_without_preview_service_still_succeeds():
    tool, ctx = upload_env(FakeMcp(), "dokumen/a.pdf")
    ctx.bot_data.pop("preview")
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert out.startswith("Tersimpan di Drive") and ctx.preview_buttons == []


@arun
async def test_upload_routine_mode_no_button_no_call():
    mcp = FakeMcp()
    tool, ctx = upload_env(mcp, "dokumen/a.pdf", mode="routine")
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert out.startswith("Tersimpan di Drive") and mcp.calls == [] and ctx.preview_buttons == []


@pytest.mark.parametrize(
    "kw",
    [
        dict(exc=McpError("boom")),
        dict(exc=RuntimeError("x")),
        dict(reply=McpResult("nope", True)),
        dict(reply=McpResult(json.dumps({"ok": True, "url": "http://x.id/p/AbCdEf0123456789xyz"}), False)),
        dict(reply=McpResult("not json", False)),
        dict(delay=2.0),
    ],
)
@arun
async def test_upload_survives_preview_failure_without_extra_text(kw):
    tool, ctx = upload_env(FakeMcp(**kw), "dokumen/a.pdf")
    ctx.bot_data["preview"] = service(ctx.bot_data["preview"]._client, timeout=0.2)
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert out.startswith("Tersimpan di Drive: dokumen/a.pdf\nNama file: a.pdf")
    assert "kirim balik" not in out and ctx.preview_buttons == []  # rule lives in behavior_rules


@arun
async def test_upload_call_is_capped_by_short_timeout(monkeypatch):
    from app.agent import preview_auto

    monkeypatch.setattr(preview_auto, "AUTO_TIMEOUT", 0.1)
    tool, ctx = upload_env(FakeMcp(delay=5.0), "dokumen/a.pdf")
    ctx.bot_data["preview"] = service(ctx.bot_data["preview"]._client, timeout=30)
    loop_start = asyncio.get_running_loop().time()
    out = await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert asyncio.get_running_loop().time() - loop_start < 2
    assert out.startswith("Tersimpan di Drive") and ctx.preview_buttons == []


@arun
async def test_preview_url_not_logged(caplog):
    caplog.set_level(logging.DEBUG)
    tool, ctx = upload_env(FakeMcp(exc=McpError(URL)), "dokumen/a.pdf")
    await tool.handler(ctx, {"title": "judul apa saja", "folder": "dokumen"})
    assert URL not in caplog.text and "AbCdEf0123456789xyz" not in caplog.text


# --------------------------------------------------------------- note_save

class FakeCapture:
    def __init__(self, path="notes/2026/rapat-besok.md"):
        self.path = path

    async def save_text(self, message_id, text, now, title=None):
        return SimpleNamespace(saved=True, path=self.path, message=None)


def note_ctx(mcp, mode="chat", enabled=True, path="notes/2026/rapat-besok.md"):
    bot_data = {"capture_service": FakeCapture(path), "store": None, "preview": service(mcp, enabled)}
    return ToolContext(bot_data, None, 7, NOW, mode)


@arun
async def test_note_save_attaches_buka_catatan():
    mcp = FakeMcp()
    ctx = note_ctx(mcp)
    out = await build_note_tools()[0].handler(ctx, {"text": "rapat besok"})
    assert out == "Catatan tersimpan: notes/2026/rapat-besok.md"
    assert [c["path"] for c in mcp.calls] == ["notes/2026/rapat-besok.md"]
    assert [b.label for b in ctx.preview_buttons] == ["Buka Catatan"]


@pytest.mark.parametrize("mode,enabled", [("routine", True), ("chat", False)])
@arun
async def test_note_save_no_button_when_routine_or_disabled(mode, enabled):
    mcp = FakeMcp()
    ctx = note_ctx(mcp, mode=mode, enabled=enabled)
    out = await build_note_tools()[0].handler(ctx, {"text": "rapat besok"})
    assert out.startswith("Catatan tersimpan") and mcp.calls == [] and ctx.preview_buttons == []


@arun
async def test_note_save_failure_of_preview_is_silent():
    ctx = note_ctx(FakeMcp(exc=McpError("x")))
    out = await build_note_tools()[0].handler(ctx, {"text": "rapat besok"})
    assert out == "Catatan tersimpan: notes/2026/rapat-besok.md" and ctx.preview_buttons == []


# --------------------------------------------------------- mcp_write_file

class ListedClient:
    def __init__(self, result=None, tools=None):
        self.result = result or McpResult("Wrote 5 bytes", False)
        self.calls: list[tuple] = []
        schema = {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"},
                                           "overwrite": {"type": "boolean"}}}
        self._tools = tools or [
            McpTool("write_file", "d", schema, read_only=False, destructive=False),
            McpTool("append_file", "d", schema, read_only=False, destructive=False),
            McpTool("delete_path", "d", {"type": "object", "properties": {"path": {"type": "string"}}},
                    read_only=False, destructive=True),
            McpTool("move_path", "d", {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}}},
                    read_only=False, destructive=True),
        ]

    async def list_tools(self):
        return self._tools

    async def call_tool(self, name, args, *, retry_on_network):
        self.calls.append((name, args))
        return self.result


async def amcp_tools(client):
    provider = McpToolProvider(client, ttl_seconds=60)
    assert await provider.refresh()
    return {t.name: t for t in await provider.tools()}


def mcp_tools(client):
    return asyncio.run(amcp_tools(client))


def mcp_ctx(mcp, mode="chat"):
    return ToolContext({"preview": service(mcp)}, None, 1, NOW, mode)


@arun
async def test_mcp_write_file_md_success_attaches_button():
    mcp = FakeMcp()
    tools = await amcp_tools(ListedClient())
    ctx = mcp_ctx(mcp)
    out = await tools["mcp_write_file"].handler(ctx, {"path": "notes/x.md", "content": "hi"})
    assert out == "Wrote 5 bytes"
    assert [c["path"] for c in mcp.calls] == ["notes/x.md"]
    assert [b.label for b in ctx.preview_buttons] == ["Buka Catatan"]


@arun
async def test_mcp_write_file_unsupported_ext_no_call():
    mcp = FakeMcp()
    ctx = mcp_ctx(mcp)
    out = await (await amcp_tools(ListedClient()))["mcp_write_file"].handler(ctx, {"path": "a/b.zip", "content": "x"})
    assert out == "Wrote 5 bytes" and mcp.calls == [] and ctx.preview_buttons == []


@arun
async def test_mcp_write_file_error_no_button():
    mcp = FakeMcp()
    ctx = mcp_ctx(mcp)
    tools = await amcp_tools(ListedClient(McpResult("denied", True)))
    out = await tools["mcp_write_file"].handler(ctx, {"path": "a.md", "content": "x"})
    assert out == "Error: denied" and mcp.calls == [] and ctx.preview_buttons == []


@arun
async def test_mcp_append_and_move_get_no_button():
    mcp = FakeMcp()
    ctx = mcp_ctx(mcp)
    tools = await amcp_tools(ListedClient())
    await tools["mcp_append_file"].handler(ctx, {"path": "a.md", "content": "x"})
    await tools["mcp_move_path"].handler(ctx, {"from": "a.md", "to": "b.md"})
    assert mcp.calls == [] and ctx.preview_buttons == []


@arun
async def test_mcp_write_file_routine_and_preview_failure():
    mcp = FakeMcp()
    ctx = mcp_ctx(mcp, mode="routine")
    out = await (await amcp_tools(ListedClient()))["mcp_write_file"].handler(ctx, {"path": "a.md", "content": "x"})
    assert out == "Wrote 5 bytes" and mcp.calls == []
    bad = FakeMcp(exc=McpError("x"))
    ctx = mcp_ctx(bad)
    out = await (await amcp_tools(ListedClient()))["mcp_write_file"].handler(ctx, {"path": "a.md", "content": "x"})
    assert out == "Wrote 5 bytes" and ctx.preview_buttons == []


# --------------------------------------------- runner: pending flow unchanged

class Script:
    def __init__(self, calls):
        self.calls, self.n = calls, 0
        self.seen: list[list[dict]] = []

    async def complete(self, messages, tools, *, need_vision=False, deadline):
        self.seen.append(messages)
        self.n += 1
        if self.n == 1:
            return LlmReply("", tuple(self.calls), "nim")
        return LlmReply("selesai", (), "nim")


def run_agent(calls, tools, mcp, text="x", history=()):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    store = Store(str(Path(tmp.name) / "bot.db"))
    try:
        reg = ToolRegistry()
        for t in tools:
            reg.register(t)
        llm = Script(calls)
        ctx = ToolContext({"store": store, "preview": service(mcp)}, None, 1, NOW, "chat")
        runner = AgentRunner(llm, reg, AgentConfig(), now_fn=lambda: NOW)
        res = asyncio.run(runner.run(AgentRequest(text, context=list(history)), ctx))
        return res, llm
    finally:
        store.close()
        tmp.cleanup()


def test_runner_delivers_button_and_model_never_sees_url():
    mcp = FakeMcp()
    ctx_tools = build_note_tools()
    tool_ctx_bot = {"capture_service": FakeCapture()}
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    store = Store(str(Path(tmp.name) / "bot.db"))
    try:
        reg = ToolRegistry()
        reg.register(ctx_tools[0])
        llm = Script((ToolCall("1", "note_save", json.dumps({"text": "halo"})),))
        ctx = ToolContext({"store": store, "preview": service(mcp), **tool_ctx_bot}, None, 1, NOW, "chat")
        res = asyncio.run(AgentRunner(llm, reg, AgentConfig(), now_fn=lambda: NOW).run(AgentRequest("catat halo"), ctx))
    finally:
        store.close()
        tmp.cleanup()
    assert [b.label for b in res.buttons] == ["Buka Catatan"]
    assert URL not in json.dumps(llm.seen) and "AbCdEf" not in json.dumps(llm.seen)
    assert URL not in res.text


def test_pending_confirmation_has_no_button_for_write_file_overwrite():
    mcp = FakeMcp()
    tools = mcp_tools(ListedClient())
    res, _ = run_agent(
        (ToolCall("1", "mcp_write_file", json.dumps({"path": "a.md", "content": "x", "overwrite": True})),),
        [tools["mcp_write_file"]],
        mcp,
    )
    assert res.pending is not None and res.buttons == () and mcp.calls == []


# ----------------------------------------------------------- delete flow

@pytest.mark.parametrize(
    "text",
    [
        "hapus file tadi", "gak jadi, hapus aja", "gak jadi hapus aja", "nggak jadi, buang aja",
        "buang", "batalkan upload itu", "singkirkan file itu", "delete it", "remove folder kosong",
        "tolong hapusin yang tadi", "pindahkan ke dokumen",
    ],
)
def test_router_delete_words_open_drive_group(text):
    groups = select_groups(text)
    assert groups is None or {"drive", "mcp"} <= groups


def test_router_delete_followup_with_history_keeps_drive():
    history = [{"role": "assistant", "content": "Tersimpan di Drive: dokumen/a.jpg"}]
    groups = select_groups("gak jadi, hapus aja", history)
    assert groups is not None and {"drive", "mcp"} <= groups


def test_delete_tool_requires_confirmation_card():
    tools = mcp_tools(ListedClient())
    assert tools["mcp_delete_path"].risk is Risk.DESTRUCTIVE
    assert tools["mcp_move_path"].risk is Risk.DESTRUCTIVE
    assert tools["mcp_write_file"].risk is Risk.WRITE


def test_agent_delete_call_creates_confirmation_card_with_exact_path():
    mcp = FakeMcp()
    client = ListedClient()
    tools = mcp_tools(client)
    history = [{"role": "assistant", "content": "Tersimpan di Drive: dokumen/foto-ktp.jpg\nNama file: foto-ktp.jpg"}]
    res, llm = run_agent(
        (ToolCall("1", "mcp_delete_path", json.dumps({"path": "dokumen/foto-ktp.jpg"})),),
        [tools["mcp_delete_path"]],
        mcp,
        text="gak jadi, hapus aja",
        history=history,
    )
    assert res.pending is not None and "dokumen/foto-ktp.jpg" in res.pending.summary
    assert client.calls == []  # nothing runs before the user confirms
    sent = llm.seen[0]
    assert "dokumen/foto-ktp.jpg" in json.dumps(sent, ensure_ascii=False)  # previous result is in context
    assert "WAJIB panggil mcp_delete_path" in sent[0]["content"]


def test_prompt_delete_rule_and_routine_has_no_delete():
    chat = chat_system_prompt()
    assert "WAJIB panggil mcp_delete_path" in chat and "mcp_move_path" in chat
