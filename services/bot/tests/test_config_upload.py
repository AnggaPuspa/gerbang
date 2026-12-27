"""Upload settings, agent wiring with upload off/on, routing precedence and LMS safety."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import dispatch as d
from app.agent.setup import build_agent
from app.agent.tools import Risk
from app.agent.tools_lms_submit import build_submit_tools
from app.config import ConfigError, Settings
from app.logging_setup import RedactionFilter, collect_secrets
from app.routing import MessageFacts, MessageKind as K, ReplyTarget as T, Route, decide_route

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token-xyz", "TELEGRAM_ALLOWED_USER_ID": "42"}
KEYS = {"NVIDIA_API_KEY": "nv-key-1", "NVIDIA_MODEL": "nim-test-model"}


def env(**extra):
    return {**BASE, **extra}


def test_defaults_disabled():
    s = Settings.from_env(env())
    assert s.drive_mcp_base_url == "" and s.drive_mcp_token == ""
    assert (s.drive_upload_max_mb, s.drive_upload_timeout_seconds) == (20, 120)
    assert (s.attachment_ttl_minutes, s.snippet_max_chars) == (30, 1500)
    assert (s.snippet_pdf_pages, s.snippet_pdf_max_mb) == (3, 6)


def test_base_url_falls_back_to_mcp_origin_and_token_fallback():
    s = Settings.from_env(env(MCP_SERVER_URL="http://drive-mcp:8000/mcp", MCP_AUTH_TOKEN="tok"))
    assert s.drive_mcp_base_url == "http://drive-mcp:8000" and s.drive_mcp_token == "tok"
    s = Settings.from_env(env(DRIVE_MCP_BASE_URL="https://x.example.com/", DRIVE_MCP_TOKEN="own", MCP_AUTH_TOKEN="tok"))
    assert s.drive_mcp_base_url == "https://x.example.com" and s.drive_mcp_token == "own"


@pytest.mark.parametrize(
    "name,value",
    [("DRIVE_MCP_BASE_URL", "ftp://x"), ("DRIVE_MCP_BASE_URL", "http://"), ("DRIVE_MCP_BASE_URL", "nonsense"),
     ("DRIVE_MCP_BASE_URL", "http://u:p@host"), ("DRIVE_UPLOAD_MAX_MB", "21"), ("DRIVE_UPLOAD_MAX_MB", "0"),
     ("DRIVE_UPLOAD_TIMEOUT_SECONDS", "5"), ("ATTACHMENT_TTL_MINUTES", "241"), ("SNIPPET_MAX_CHARS", "100"),
     ("SNIPPET_PDF_PAGES", "6"), ("SNIPPET_PDF_MAX_MB", "13"), ("SNIPPET_PDF_MAX_MB", "abc")],
)
def test_invalid_values_name_only_the_variable(name, value):
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(env(**{name: value}))
    assert ei.value.variable == name
    assert value not in str(ei.value) or value in ("0",)


def test_token_is_secret_everywhere(caplog):
    s = Settings.from_env(env(DRIVE_MCP_TOKEN="dtok-SECRET-1", DRIVE_MCP_BASE_URL="http://h"))
    assert "dtok-SECRET-1" not in repr(s) and "dtok-SECRET-1" not in str(s)
    assert "dtok-SECRET-1" in collect_secrets(s)
    assert "[REDACTED]" in RedactionFilter(collect_secrets(s)).redact("auth dtok-SECRET-1")


def test_upload_off_has_no_tool_and_on_registers_it():
    off = Settings.from_env(env(**KEYS))
    bundle = build_agent(off, {}, None)
    assert bundle is not None and "drive_upload" not in bundle.registry.names() and bundle.uploader is None
    bot_data = {}
    on = Settings.from_env(env(**KEYS, DRIVE_MCP_BASE_URL="http://drive-mcp:8000", DRIVE_MCP_TOKEN="t"))
    bundle = build_agent(on, bot_data, None)
    assert "drive_upload" in bundle.registry.names() and bundle.uploader is not None
    assert "recent_attachments" in bot_data
    # no token: stays off instead of failing startup
    no_tok = Settings.from_env(env(**KEYS, DRIVE_MCP_BASE_URL="http://drive-mcp:8000"))
    assert "drive_upload" not in build_agent(no_tok, {}, None).registry.names()


def facts(kind, **kw):
    base = dict(kind=kind, starts_with_slash=False, is_forward=False, url_only=False,
                reply_target=T.NONE, session_active=False, agent_enabled=True)
    base.update(kw)
    return MessageFacts(**base)


def test_document_file_routing():
    assert decide_route(facts(K.DOCUMENT_FILE)) is Route.AGENT
    assert decide_route(facts(K.DOCUMENT_FILE, agent_enabled=False)) is Route.UNSUPPORTED
    assert decide_route(facts(K.DOCUMENT_FILE, is_forward=True)) is Route.UNSUPPORTED
    assert decide_route(facts(K.DOCUMENT_FILE, reply_target=T.QUIZ)) is Route.UNSUPPORTED
    assert decide_route(facts(K.DOCUMENT_SUBMIT)) is Route.AGENT


def test_text_precedence_unchanged():
    assert decide_route(facts(K.TEXT, reply_target=T.QUIZ)) is Route.QUIZ_ANSWER
    assert decide_route(facts(K.TEXT, reply_target=T.EDIT_PROMPT)) is Route.ROUTINE_INPUT
    assert decide_route(facts(K.TEXT, reply_target=T.ANSWER_ACTIVE)) is Route.FOLLOWUP
    assert decide_route(facts(K.TEXT, starts_with_slash=True)) is Route.COMMAND
    assert decide_route(facts(K.TEXT, session_active=True)) is Route.AGENT


def doc(mime="application/pdf"):
    return SimpleNamespace(mime_type=mime, file_name="a.pdf")


def msg(**kw):
    base = dict(text=None, voice=None, audio=None, photo=None, document=None, caption=None)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "caption,kind",
    [("simpan ke drive courses", K.DOCUMENT_SUBMIT), ("up ke drive", K.DOCUMENT_SUBMIT),
     ("taruh di drive", K.DOCUMENT_SUBMIT), ("kumpulkan ke tugas uas", K.DOCUMENT_SUBMIT),
     ("baca dulu file ini", K.DOCUMENT_SUBMIT), ("catatan rapat", K.DOCUMENT_SUBMIT), ("aplaod", K.DOCUMENT_SUBMIT), ("   ", K.DOCUMENT_FILE), (None, K.DOCUMENT_FILE)],
)
def test_document_kind(caption, kind):
    assert d._kind(msg(document=doc(), caption=caption)) is kind


def test_image_document_with_drive_caption_stays_vision():
    assert d._kind(msg(document=doc("image/png"), caption="up ke drive")) is K.IMAGE_DOCUMENT
    assert d._kind(msg(document=doc("image/png"), caption="kumpul tugas")) is K.DOCUMENT_SUBMIT
    assert d._kind(msg(photo=[object()], caption="up ke drive")) is K.PHOTO


def test_lms_submit_tool_still_destructive():
    tool = next(t for t in build_submit_tools(None) if t.name == "lms_tugas_kumpul")
    assert tool.risk is Risk.DESTRUCTIVE
