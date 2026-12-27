"""Preview Web App button: service, markup, delivery, router, prompt, logging, MCP exclusion."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram import InlineKeyboardMarkup, WebAppInfo
from telegram.error import BadRequest

from app.agent import preview as pv
from app.agent.config import AgentConfig
from app.agent.handlers import _deliver, answer_keyboard, confirm_keyboard
from app.agent.llm import LlmReply, ToolCall
from app.agent.mcp_client import McpAuthError, McpError, McpResult, McpTool, McpUnavailable
from app.agent.preview import PreviewButton, PreviewService, build_markup
from app.agent.prompts import chat_system_prompt, routine_system_prompt
from app.agent.router import select_groups
from app.agent.runner import AgentRequest, AgentResult, AgentRunner, PendingInfo, confirmation_html
from app.agent.tools import Risk, Tool, ToolContext, ToolRegistry
from app.agent.tools_mcp import McpToolProvider
from app.agent.tools_preview import build_preview_tools
from app.logging_setup import RedactionFilter
from app.store import Store

LOCAL_TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 1, 5, 8, 30, tzinfo=LOCAL_TZ)
URL = "https://drive-mcp.example.id/p/AbCdEf0123456789xyz"


def run(coro):
    return asyncio.run(coro)


def ok_text(url=URL, kind="pdf", name="a.pdf"):
    return json.dumps({"ok": True, "url": url, "type": kind, "filename": name, "size": 10,
                       "extension": ".pdf", "expires_at": "x", "expires_in_seconds": 1800})


class FakeMcp:
    def __init__(self, reply=None, exc=None, delay=0.0):
        self.reply, self.exc, self.delay = reply, exc, delay
        self.calls: list[tuple] = []

    async def call_tool(self, name, args, *, retry_on_network):
        self.calls.append((name, args, retry_on_network))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return self.reply


def svc(**kw):
    client = FakeMcp(**kw)
    return PreviewService(client, True, timeout=0.3), client


def ctx_for(service, mode="chat"):
    return ToolContext({"preview": service} if service else {}, None, 1, NOW, mode)


def tool():
    return build_preview_tools(None)[0]


# ------------------------------------------------------------- mapping

@pytest.mark.parametrize("ext,kind", sorted(pv.PREVIEW_TYPES.items()))
def test_type_and_label_for_every_extension(ext, kind):
    assert pv.preview_type(f"dir/file{ext.upper()}") == kind
    label = pv.label_for(kind)
    assert label.startswith("Buka") and label != ""


def test_labels():
    assert pv.label_for("pdf") == "Buka PDF"
    assert pv.label_for("markdown") == "Buka Catatan"
    assert pv.label_for("image") == "Buka Gambar"
    assert pv.label_for("csv") == pv.label_for("xlsx") == "Buka Tabel"
    assert pv.label_for("docx") == "Buka Dokumen"
    assert pv.label_for("text") == "Buka Kode"
    assert pv.label_for("zzz") == "Buka File"


@pytest.mark.parametrize("path", ["a.pptx", "b.zip", "c", "d.doc"])
def test_unsupported_types(path):
    assert pv.preview_type(path) is None


@pytest.mark.parametrize("url,good", [
    (URL, True), ("http://x.id/p/abc", False), ("javascript:alert(1)", False), ("", False),
    (None, False), ("https://", False), ("https://x.id/p/a b", False),
    ("https://x.id/p/a\nb", False), ("https://x.id/" + "a" * 2100, False),
])
def test_https_validation(url, good):
    assert pv.is_valid_https_url(url) is good


def test_redact_preview_urls():
    out = pv.redact_preview_urls(f"lihat {URL} dan {URL}.")
    assert "AbCdEf" not in out and out.count("/p/[REDACTED]") == 2
    assert pv.redact_preview_urls("tanpa url") == "tanpa url"


def test_redact_keeps_ordinary_p_links():
    text = "cek https://shop.example/p/product-123 dan /p/abcdefgh12"
    assert pv.redact_preview_urls(text) == text


@pytest.mark.parametrize("kind", ["pdf", "markdown", "image", "text", "csv", "docx", "xlsx"])
def test_web_app_button_for_each_type(kind):
    m = build_markup([PreviewButton(pv.label_for(kind), URL)], private=True)
    btn = m.inline_keyboard[0][0]
    assert isinstance(btn.web_app, WebAppInfo) and btn.web_app.url == URL and btn.url is None


def test_url_button_when_not_private_and_invalid_skipped():
    m = build_markup([PreviewButton("Buka PDF", URL), PreviewButton("x", "http://bad")], private=False)
    assert len(m.inline_keyboard[0]) == 1
    assert m.inline_keyboard[0][0].url == URL and m.inline_keyboard[0][0].web_app is None
    assert build_markup([PreviewButton("x", "http://bad")], private=True) is None


def test_repr_hides_url():
    assert "AbCdEf" not in repr(PreviewButton("a", URL))


# ------------------------------------------------------------- service

def test_service_success_and_call_shape():
    s, c = svc(reply=McpResult(ok_text(), False))
    r = run(s.request("tugas/a.pdf"))
    assert r.ok and r.url == URL and r.type == "pdf"
    assert c.calls == [("create_preview_link", {"path": "tugas/a.pdf"}, False)]


@pytest.mark.parametrize("kw", [
    {"exc": McpError("Unknown tool: create_preview_link")},
    {"exc": McpUnavailable("x")},
    {"exc": McpAuthError("x")},
    {"exc": RuntimeError("boom")},
    {"reply": McpResult("Unknown tool: create_preview_link", True)},
    {"reply": McpResult("not json", False)},
    {"reply": McpResult("[1]", False)},
    {"reply": McpResult("", False)},
    {"reply": McpResult(json.dumps({"ok": False}), False)},
    {"reply": McpResult(json.dumps({"ok": True}), False)},
    {"reply": McpResult(ok_text(url="http://x.id/p/abcdefgh"), False)},
    {"reply": McpResult(ok_text(url="javascript:alert(1)"), False)},
    {"reply": McpResult(ok_text(url=""), False)},
    {"delay": 2.0, "reply": McpResult(ok_text(), False)},
])
def test_service_fallbacks_never_raise(kw):
    s, _ = svc(**kw)
    r = run(s.request("a.pdf"))
    assert r.ok is False and r.url == "" and r.reason


@pytest.mark.parametrize("text,needle", [
    ("Unsupported file type", "belum bisa dipratinjau"),
    ("Path is protected", "dilindungi"),
    ("Forbidden", "dilindungi"),
    ("File not found", "tidak ditemukan"),
    ("Path is a directory", "folder"),
    ("File too large", "terlalu besar"),
])
def test_service_error_text_mapping(text, needle):
    s, _ = svc(reply=McpResult(text, True))
    assert needle in run(s.request("a.pdf")).reason


def test_service_disabled_makes_no_call():
    c = FakeMcp(reply=McpResult(ok_text(), False))
    r = run(PreviewService(c, enabled=False).request("a.pdf"))
    assert not r.ok and c.calls == []


def test_service_logs_no_url(caplog):
    s, _ = svc(exc=McpError(f"boom {URL}"))
    with caplog.at_level(logging.DEBUG):
        run(s.request("a.pdf"))
    assert "AbCdEf" not in caplog.text and "boom" not in caplog.text


# ---------------------------------------------------------- drive_preview

def test_tool_success_attaches_button_without_url():
    s, c = svc(reply=McpResult(ok_text(), False))
    ctx = ctx_for(s)
    out = run(tool().handler(ctx, {"path": "tugas/a.pdf"}))
    assert "Buka PDF" in out and "AbCdEf" not in out and "http" not in out
    assert [b.url for b in ctx.preview_buttons] == [URL]
    out2 = run(tool().handler(ctx, {"path": "tugas/a.pdf"}))
    assert len(ctx.preview_buttons) == 1 and "Buka PDF" in out2


def test_tool_caps_buttons_at_three():
    ctx = ctx_for(None)
    for i in range(5):
        s, _ = svc(reply=McpResult(ok_text(url=f"https://x.id/p/token{i}abcdefgh"), False))
        ctx.bot_data["preview"] = s
        run(tool().handler(ctx, {"path": f"a{i}.pdf"}))
    assert len(ctx.preview_buttons) == 3


@pytest.mark.parametrize("path", ["a.pptx", "dir/b.zip", "noext"])
def test_tool_unsupported_never_calls_server(path):
    s, c = svc(reply=McpResult(ok_text(), False))
    ctx = ctx_for(s)
    out = run(tool().handler(ctx, {"path": path}))
    assert c.calls == [] and "drive_send" in out and not ctx.preview_buttons


def test_tool_routine_mode_no_button_no_call():
    s, c = svc(reply=McpResult(ok_text(), False))
    ctx = ctx_for(s, mode="routine")
    out = run(tool().handler(ctx, {"path": "a.pdf"}))
    assert c.calls == [] and not ctx.preview_buttons and "rutinitas" in out


def test_tool_service_missing_or_disabled():
    assert "drive_send" in run(tool().handler(ctx_for(None), {"path": "a.pdf"}))
    c = FakeMcp(reply=McpResult(ok_text(), False))
    off = PreviewService(c, enabled=False)
    assert "drive_send" in run(tool().handler(ctx_for(off), {"path": "a.pdf"}))
    assert c.calls == []


@pytest.mark.parametrize("kw", [
    {"exc": McpError("Unknown tool")}, {"exc": McpUnavailable("x")}, {"delay": 2.0},
    {"reply": McpResult(ok_text(url="http://x.id/p/abcdefgh"), False)},
    {"reply": McpResult("garbage", False)},
])
def test_tool_failure_offers_drive_send(kw):
    s, _ = svc(**{"reply": McpResult(ok_text(), False), **kw})
    ctx = ctx_for(s)
    out = run(tool().handler(ctx, {"path": "a.pdf"}))
    assert "drive_send" in out and not ctx.preview_buttons


def test_tool_suggests_close_matches_when_missing_locally(tmp_path):
    from app.drive.reader import DriveReader

    root = tmp_path / "d"
    (root / "tugas").mkdir(parents=True)
    (root / "tugas" / "Pedoman TA.pdf").write_bytes(b"%PDF")
    reader = DriveReader(str(root), send_max_bytes=1000)
    t = build_preview_tools(reader)[0]
    s, c = svc(reply=McpResult(ok_text(), False))
    out = run(t.handler(ctx_for(s), {"path": "tugas/pedoman ta.pdf"}))
    assert "tugas/Pedoman TA.pdf" in out and c.calls == []
    out = run(t.handler(ctx_for(s), {"path": "tugas/Pedoman TA.pdf"}))
    assert len(c.calls) == 1 and "Buka PDF" in out


def test_tool_metadata():
    t = tool()
    assert t.name == "drive_preview" and t.risk is Risk.READ and t.group == "drive"
    assert t.status.startswith("👁")


# ------------------------------------------------- runner buttons / pending

class OneShotLlm:
    def __init__(self, calls):
        self.calls = calls
        self.n = 0

    async def complete(self, messages, tools, *, need_vision=False, deadline):
        self.n += 1
        if self.n == 1:
            return LlmReply("", tuple(self.calls), "nim")
        return LlmReply("selesai", (), "nim")


def _run_agent(mode, calls, extra_tools=()):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    store = Store(str(Path(tmp.name) / "bot.db"))
    try:
        s, _ = svc(reply=McpResult(ok_text(), False))
        reg = ToolRegistry()
        reg.register(build_preview_tools(None)[0])
        for t in extra_tools:
            reg.register(t)
        ctx = ToolContext({"store": store, "preview": s}, None, 1, NOW, mode)
        runner = AgentRunner(OneShotLlm(calls), reg, AgentConfig(), now_fn=lambda: NOW)
        return run(runner.run(AgentRequest("buka", mode=mode), ctx))
    finally:
        store.close()
        tmp.cleanup()


def _danger():
    async def h(ctx, args):
        return "x"

    return Tool("danger", "d", {"type": "object", "properties": {}}, Risk.DESTRUCTIVE, h, "s", group="mcp")


def test_runner_attaches_buttons_in_chat_mode():
    res = _run_agent("chat", (ToolCall("1", "drive_preview", json.dumps({"path": "a.pdf"})),))
    assert [b.url for b in res.buttons] == [URL] and res.pending is None


def test_runner_no_buttons_in_routine_mode():
    res = _run_agent("routine", (ToolCall("1", "drive_preview", json.dumps({"path": "a.pdf"})),))
    assert res.buttons == ()


def test_runner_no_buttons_when_pending():
    res = _run_agent(
        "chat",
        (
            ToolCall("1", "drive_preview", json.dumps({"path": "a.pdf"})),
            ToolCall("2", "danger", "{}"),
        ),
        extra_tools=[_danger()],
    )
    assert res.pending is not None and res.buttons == ()


def test_confirmation_output_unchanged():
    assert confirmation_html("Hapus <a>").startswith("⚠️") or "Hapus" in confirmation_html("Hapus <a>")
    assert "&lt;a&gt;" in confirmation_html("Hapus <a>")
    kb = confirm_keyboard("tok")
    assert all(b.web_app is None and b.url is None for r in kb.inline_keyboard for b in r)
    assert [b.callback_data for r in kb.inline_keyboard for b in r][-1].endswith("tok")


# ------------------------------------------------------------- _deliver

class Msg:
    def __init__(self, chat_type="private", fail_on=(), no_chat=False):
        self.sent: list[dict] = []
        self.fail_on = list(fail_on)  # raise BadRequest while markup has this kind
        if not no_chat:
            self.chat = SimpleNamespace(type=chat_type)

    async def reply_text(self, text, **kw):
        markup = kw.get("reply_markup")
        kinds = set()
        if markup is not None:
            for row in markup.inline_keyboard:
                for b in row:
                    if b.web_app is not None:
                        kinds.add("web_app")
                    if b.url is not None:
                        kinds.add("url")
        if any(k in kinds for k in self.fail_on):
            raise BadRequest("Button_type_invalid")
        self.sent.append({"text": text, "markup": markup, "kw": kw})


class Store2:
    def __init__(self):
        self.rows = []

    def agent_turns_add(self, rows, keep):
        self.rows.extend(rows)


def deliver(msg, text="Ini filenya", buttons=(PreviewButton("Buka PDF", URL),)):
    store = Store2()
    res = AgentResult(text, buttons=tuple(buttons))
    run(_deliver(msg, store, res, context_user_text="buka", now=NOW, photo=False))
    return store


def test_deliver_merges_preview_row_above_answer_keyboard():
    msg = Msg()
    deliver(msg)
    kb = msg.sent[-1]["markup"]
    first = kb.inline_keyboard[0][0]
    assert first.web_app.url == URL and first.text == "Buka PDF"
    expected = answer_keyboard(frozenset()).inline_keyboard
    assert [[b.text for b in r] for r in kb.inline_keyboard[1:]] == [[b.text for b in r] for r in expected]


def test_deliver_without_buttons_keeps_answer_keyboard_only():
    msg = Msg()
    deliver(msg, buttons=())
    kb = msg.sent[-1]["markup"]
    assert all(b.web_app is None and b.url is None for r in kb.inline_keyboard for b in r)


def test_deliver_non_private_uses_url_button():
    msg = Msg(chat_type="group")
    deliver(msg)
    b = msg.sent[-1]["markup"].inline_keyboard[0][0]
    assert b.url == URL and b.web_app is None


def test_deliver_missing_chat_attr_treated_private():
    msg = Msg(no_chat=True)
    deliver(msg)
    assert msg.sent[-1]["markup"].inline_keyboard[0][0].web_app is not None


def test_deliver_falls_back_to_url_button_then_plain_link():
    msg = Msg(fail_on=("web_app",))
    deliver(msg)
    b = msg.sent[-1]["markup"].inline_keyboard[0][0]
    assert b.url == URL and b.web_app is None
    msg = Msg(fail_on=("web_app", "url"))
    deliver(msg)
    last = msg.sent[-1]
    assert f"Buka: {URL}" in last["text"]
    assert all(b.url is None and b.web_app is None for r in last["markup"].inline_keyboard for b in r)


def test_deliver_redacts_url_in_text_and_history():
    msg = Msg()
    store = deliver(msg, text=f"Buka di {URL} ya", buttons=())
    assert "AbCdEf" not in msg.sent[-1]["text"] and "/p/[REDACTED]" in msg.sent[-1]["text"]
    assert all("AbCdEf" not in r[1] for r in store.rows)


def test_deliver_pending_unchanged():
    msg = Msg()
    res = AgentResult("", PendingInfo("tok", "x", "Hapus a"), buttons=(PreviewButton("a", URL),))
    run(_deliver(msg, Store2(), res, context_user_text="u", now=NOW, photo=False))
    kb = msg.sent[-1]["markup"]
    assert all(b.web_app is None and b.url is None for r in kb.inline_keyboard for b in r)


# ------------------------------------------------- MCP exclusion / router / prompt

class ListClient:
    async def list_tools(self):
        mk = lambda n: McpTool(n, "d", {"type": "object", "properties": {}}, read_only=True)
        return [mk("list_dir"), mk("create_preview_link")]


def test_mcp_provider_excludes_create_preview_link():
    p = McpToolProvider(ListClient(), ttl_seconds=60)
    assert run(p.refresh())
    names = [t.name for t in run(p.tools())]
    assert "mcp_list_dir" in names and "mcp_create_preview_link" not in names


@pytest.mark.parametrize("text", ["buka Pedoman TA", "buka catatan X", "lihat file Y", "preview laporan",
                                  "bukain modul"])
def test_router_preview_intent_includes_drive(text):
    groups = select_groups(text)
    assert groups is None or "drive" in groups


def test_router_buka_adds_drive_when_alone_domain():
    assert "drive" in select_groups("buka catatan rapat") 
    assert "drive" in (select_groups("kirim file-nya ke sini") or {"drive"})


def test_prompt_has_both_intent_rules():
    chat = chat_system_prompt()
    assert "drive_preview" in chat and "drive_send" in chat and "jangan tulis URL" in chat
    from app.agent.tools_preview import build_preview_tools
    desc = build_preview_tools(None)[0].description
    assert "destination='preview'" in desc and "drive_send" in desc  # moved from the prompt
    assert "drive_preview" in routine_system_prompt()


# ------------------------------------------------------------- logging

def _record(msg, args=None, exc=None):
    return logging.LogRecord("t", logging.WARNING, __file__, 1, msg, args, exc)


@pytest.mark.parametrize("secrets", [(), ("topsecret",)])
def test_log_redacts_preview_token(secrets):
    f = RedactionFilter(secrets)
    r = _record("opened %s", (URL,))
    f.filter(r)
    assert "AbCdEf" not in r.getMessage() and "/p/[REDACTED]" in r.getMessage()
    try:
        raise ValueError(f"bad {URL}")
    except ValueError:
        import sys

        r2 = _record("failed", None, sys.exc_info())
    f.filter(r2)
    assert "AbCdEf" not in (r2.exc_text or "")


def test_log_filter_keeps_secret_redaction():
    f = RedactionFilter(("topsecret",))
    r = _record("x topsecret y")
    f.filter(r)
    assert "topsecret" not in r.getMessage()
