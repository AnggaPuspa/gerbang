from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from gateway.audit import tool_field
from gateway.breaker import Breaker
from gateway.config import ConfigError, Settings, drive_host_looks_public
from gateway.drive_upstream import DriveUnavailable, DriveUpstream
from gateway.logging_setup import JsonFormatter, RedactingFilter
from gateway.lms_policy import lms_route, shape_tools
from gateway.ratelimit import BucketLimiter
from tests.conftest import Clock, make_env
from tests.drive_helpers import DRIVE_ENV, build_rig, capture_logs, rig, rig_factory, rpc_list  # noqa: F401
from tests.drive_mock import DRIVE_TOKEN, SNAPSHOT, DriveMock, tool
from tests.upstream_mock import StreamingASGITransport


def settings_for(tmp_path: Path, **env: str) -> Settings:
    return Settings.from_env(make_env(tmp_path, **{**DRIVE_ENV, **env}))


def upstream_for(tmp_path: Path, mock: DriveMock, clock: Clock, **env: str) -> DriveUpstream:
    client = httpx.AsyncClient(transport=StreamingASGITransport(mock), base_url="http://drive-mcp:8000")
    return DriveUpstream(settings_for(tmp_path, **env), client, clock)


# ---- config ----
def test_defaults_keep_today_behavior(tmp_path: Path) -> None:
    s = Settings.from_env(make_env(tmp_path))
    assert s.drive_upstream_enabled is False and s.drive_upstream_token == ""
    assert s.lms_tool_allowlist == () and s.lms_enabled is False and s.scopes == ("mcp",)
    assert settings_for(tmp_path).lms_tool_allowlist == tuple(SNAPSHOT)  # LMS_ENABLED=true
    assert (s.lms_rate_limit_per_minute, s.lms_live_rate_limit_per_minute) == (30, 10)
    assert (s.drive_upstream_timeout, s.drive_list_cache_ttl) == (30, 60)
    assert (s.drive_upstream_breaker_failures, s.drive_upstream_breaker_seconds) == (5, 30)
    assert DRIVE_TOKEN not in s.secrets_to_redact


@pytest.mark.parametrize("env,name", [
    ({"DRIVE_UPSTREAM_MCP_URL": ""}, "DRIVE_UPSTREAM_MCP_URL"),
    ({"DRIVE_UPSTREAM_MCP_URL": "ftp://drive/mcp"}, "DRIVE_UPSTREAM_MCP_URL"),
    ({"DRIVE_UPSTREAM_MCP_URL": "http:///mcp"}, "DRIVE_UPSTREAM_MCP_URL"),
    ({"DRIVE_UPSTREAM_TOKEN": "short"}, "DRIVE_UPSTREAM_TOKEN"),
    ({"DRIVE_UPSTREAM_TOKEN": ""}, "DRIVE_UPSTREAM_TOKEN"),
    ({"LMS_TOOL_ALLOWLIST": "lms tugas"}, "LMS_TOOL_ALLOWLIST"),
    ({"LMS_TOOL_ALLOWLIST": "lms_tugas,Recall"}, "LMS_TOOL_ALLOWLIST"),
    ({"LMS_TOOL_LIVE": "bad name!"}, "LMS_TOOL_LIVE"),
    ({"LMS_RATE_LIMIT_PER_MINUTE": "0"}, "LMS_RATE_LIMIT_PER_MINUTE"),
    ({"DRIVE_UPSTREAM_TIMEOUT": "x"}, "DRIVE_UPSTREAM_TIMEOUT"),
    ({"DRIVE_UPSTREAM_ENABLED": "maybe"}, "DRIVE_UPSTREAM_ENABLED"),
])
def test_config_errors_name_only_the_variable(tmp_path: Path, env: dict[str, str], name: str) -> None:
    with pytest.raises(ConfigError) as exc:
        settings_for(tmp_path, **env)
    assert exc.value.name == name
    assert DRIVE_TOKEN not in str(exc.value) and "lms tugas" not in str(exc.value)


def test_enabled_token_is_redacted(tmp_path: Path) -> None:
    assert DRIVE_TOKEN in settings_for(tmp_path).secrets_to_redact


def test_disabled_does_not_require_drive_url(tmp_path: Path) -> None:
    assert Settings.from_env(make_env(tmp_path, DRIVE_UPSTREAM_MCP_URL="garbage")).drive_upstream_enabled is False


def test_collision_with_tool_allowlist_refuses_start(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        settings_for(tmp_path, LMS_TOOL_ALLOWLIST="lms_tugas,RECALL")
    assert exc.value.name == "LMS_TOOL_ALLOWLIST"


def test_public_host_heuristic() -> None:
    assert drive_host_looks_public("https://drive-mcp.example.com/mcp")
    for ok in ("http://drive-mcp:8000/mcp", "http://10.0.0.5/mcp", "http://localhost/mcp", "http://172.18.0.3:8000/mcp"):
        assert not drive_host_looks_public(ok)


def test_public_host_warns_but_starts(tmp_path: Path, clock: Clock) -> None:
    from gateway.app import create_app

    app = create_app(settings_for(tmp_path, DRIVE_UPSTREAM_MCP_URL="https://drive.example.org/mcp"), clock=clock)
    handler = capture_logs()
    from gateway.app import _warn_drive_config
    _warn_drive_config(app.state.settings, logging.getLogger("gateway"))
    assert any("looks public" in r.getMessage() for r in handler.lines)
    app.state.db.close()


# ---- breaker and limiter ----
def test_breaker_opens_and_recovers() -> None:
    clock = Clock(0.0)
    b = Breaker(2, 10, clock)
    b.failure()
    assert b.allow()
    b.failure()
    assert not b.allow()
    clock.now = 11
    assert b.allow() and not b.allow()  # one trial, then closed to others
    b.success()
    assert b.allow() and b.allow()


def test_breaker_reopens_when_trial_fails() -> None:
    clock = Clock(0.0)
    b = Breaker(1, 5, clock)
    b.failure()
    clock.now = 6
    assert b.allow()
    b.failure()
    assert not b.allow()
    clock.now = 12
    assert b.allow()


def test_ratelimiter_window_and_retry_hint() -> None:
    clock = Clock(100.0)
    lim = BucketLimiter({"a": 2, "b": 1}, clock=clock)
    assert lim.check("p", "a") is None and lim.check("p", "a") is None
    clock.now = 110
    assert lim.check("p", "a") == 50
    assert lim.check("p", "b") is None and lim.check("q", "a") is None
    clock.now = 161
    assert lim.check("p", "a") is None


def test_ratelimiter_memory_is_bounded() -> None:
    clock = Clock(0.0)
    lim = BucketLimiter({"a": 1}, clock=clock)
    for i in range(20000):
        clock.now += 0.001
        lim.check(f"p{i}", "a")
    assert len(lim._hits) <= 5001


# ---- lms_policy ----
def test_route_is_exact_and_case_sensitive(tmp_path: Path) -> None:
    s = settings_for(tmp_path)
    assert lms_route(s, "lms_tugas") == "drive" and lms_route(s, "recall") == "hindsight"
    assert lms_route(s, "RECALL") == "hindsight"  # legacy Hindsight folding is untouched
    for name in ("LMS_TUGAS", "lms_tugas ", "x", None, 3):
        assert lms_route(s, name) is None
    off = Settings.from_env(make_env(tmp_path))
    assert lms_route(off, "lms_tugas") is None


def test_shape_tools_filters_sorts_and_strips(tmp_path: Path) -> None:
    s = settings_for(tmp_path)
    entries = [tool("lms_status"), tool("write_file"), tool("lms_jadwal"), {"name": "lms_tugas"},
               "junk", {"name": 5}, tool("lms_jadwal")]
    out = shape_tools(s, entries)
    assert [t["name"] for t in out] == ["lms_jadwal", "lms_status", "lms_tugas"]
    assert out[2]["inputSchema"] == {"type": "object"}
    for t in out:
        assert "icons" not in t and "_meta" not in t
        assert t["annotations"] == {"readOnlyHint": True, "openWorldHint": False}


# ---- audit and logging ----
def test_tool_field_hides_unknown_names() -> None:
    assert tool_field("lms_tugas", True) == ("lms_tugas", None)
    name, length = tool_field("a\nb", False)
    assert name.startswith("denied:") and "\n" not in name and length == 3
    assert tool_field(None, False)[0].startswith("denied:")


def test_json_formatter_carries_audit_fields_and_redacts() -> None:
    record = logging.LogRecord("gateway.audit", logging.INFO, "", 0, "tools/call", None, None)
    record.tool, record.result, record.client = "Bearer abc.def", "ok", f"x{DRIVE_TOKEN}"
    RedactingFilter([DRIVE_TOKEN]).filter(record)
    row = json.loads(JsonFormatter().format(record))
    assert row["result"] == "ok" and "abc.def" not in row["tool"] and DRIVE_TOKEN not in row["client"]


# ---- upstream client ----
async def test_list_cache_ttl_and_invalidation(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    up = upstream_for(tmp_path, mock, clock, DRIVE_LIST_CACHE_TTL="60")
    await up.list_tools()
    await up.list_tools()
    assert len(mock.calls) == 1
    clock.now += 61
    await up.list_tools()
    assert len(mock.calls) == 2
    mock.status = 500
    clock.now += 61
    with pytest.raises(DriveUnavailable):
        await up.list_tools()
    mock.status = 200
    await up.list_tools()  # cache was dropped on error and is refilled
    assert len(mock.calls) == 4


async def test_pagination_followed_and_capped(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.pages = [["lms_jadwal"], ["lms_tugas"], ["lms_status"]]
    up = upstream_for(tmp_path, mock, clock)
    assert [t["name"] for t in await up.list_tools()] == ["lms_jadwal", "lms_tugas", "lms_status"]
    mock2 = DriveMock()
    mock2.pages = [[f"t{i}"] for i in range(9)]
    up2 = upstream_for(tmp_path, mock2, clock)
    assert len(await up2.list_tools()) == 5 and len(mock2.calls) == 5


async def test_initialize_fallback_when_session_needed(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.require_init = True
    up = upstream_for(tmp_path, mock, clock)
    assert len(await up.list_tools()) > 0
    methods = [c["messages"][0].get("method") for c in mock.calls]
    assert methods == ["tools/list", "initialize", "notifications/initialized", "tools/list"]
    assert all(c["headers"]["authorization"] == f"Bearer {DRIVE_TOKEN}" for c in mock.calls)
    assert mock.calls[0]["headers"]["accept"] == "application/json, text/event-stream"
    assert "mcp-protocol-version" in mock.calls[0]["headers"]


async def test_sse_list(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.sse = True
    assert len(await upstream_for(tmp_path, mock, clock).list_tools()) == len(mock.pages[0])


async def test_breaker_opens_after_failures_and_closes(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.status = 500
    up = upstream_for(tmp_path, mock, clock, DRIVE_UPSTREAM_BREAKER_FAILURES="2", DRIVE_UPSTREAM_BREAKER_SECONDS="30")
    for _ in range(2):
        with pytest.raises(DriveUnavailable):
            await up.call_tool("lms_tugas", {})
    with pytest.raises(DriveUnavailable):
        await up.call_tool("lms_tugas", {})
    assert len(mock.calls) == 2
    mock.status = 200
    clock.now += 31
    assert "result" in await up.call_tool("lms_tugas", {})
    assert "result" in await up.call_tool("lms_tugas", {})


async def test_jsonrpc_error_does_not_trip_breaker(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.call_error = {"code": -32602, "message": "bad"}
    up = upstream_for(tmp_path, mock, clock, DRIVE_UPSTREAM_BREAKER_FAILURES="1")
    for _ in range(3):
        assert "error" in await up.call_tool("lms_tugas", {})


async def test_ids_do_not_leak_and_extra_fields_are_dropped(tmp_path: Path, clock: Clock) -> None:
    mock = DriveMock()
    mock.body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": []}, "x": "leak"}).encode()
    out = await upstream_for(tmp_path, mock, clock).call_tool("lms_tugas", None)
    assert out == {"result": {"content": []}}
    assert "arguments" not in mock.calls[0]["messages"][0]["params"]


async def test_disabled_no_drive_traffic_for_list(rig_factory: Any) -> None:
    rig = rig_factory(enabled=False)
    await rig.rpc(rpc_list())
    assert rig.drive.calls == []
