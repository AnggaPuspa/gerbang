"""Generic defaults: read-only tool allowlist, auth always required, LMS off, profile bank."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from gateway.config import ConfigError, Settings
from gateway.policy import tool_allowed
from tests.conftest import STATIC_KEY, add_token, make_env
from tests.test_proxy import INIT, LIST, bearer, call, post

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ALLOW = ("list_banks", "recall", "reflect")


def default_settings(tmp_path: Path, **env: str) -> Settings:
    """Settings with no TOOL_ALLOWLIST at all, i.e. what an operator gets out of the box."""
    values = make_env(tmp_path, **env)
    values.pop("TOOL_ALLOWLIST")
    values.pop("STATIC_KEY_TOOL_POLICY")
    return Settings.from_env(values)


def test_default_allowlist_is_read_only(tmp_path: Path) -> None:
    s = default_settings(tmp_path)
    assert s.tool_allowlist == DEFAULT_ALLOW
    assert not tool_allowed(s, "retain") and not tool_allowed(s, "sync_retain")
    assert all(tool_allowed(s, name) for name in DEFAULT_ALLOW)


def test_static_keys_follow_the_allowlist_by_default(tmp_path: Path) -> None:
    assert default_settings(tmp_path).static_key_tool_policy == "allowlist"
    full = Settings.from_env(make_env(tmp_path))  # test env opts in to "full"
    assert full.static_key_tool_policy == "full"


def test_retain_is_available_only_when_listed_explicitly(tmp_path: Path) -> None:
    s = Settings.from_env(make_env(tmp_path, TOOL_ALLOWLIST="list_banks,recall,reflect,retain"))
    assert tool_allowed(s, "retain")


async def test_default_gateway_lists_and_serves_read_tools_only(make_gateway: Any, mock: Any) -> None:
    app, c = await make_gateway(TOOL_ALLOWLIST="", STATIC_KEY_TOOL_POLICY="")  # empty = shipped default
    tok = add_token(app, "tok-default")
    names = [t["name"] for t in (await post(c, tok, LIST)).json()["result"]["tools"]]
    assert names == list(DEFAULT_ALLOW)
    for static in (False, True):
        token = STATIC_KEY if static else tok
        r = await post(c, token, call("retain", {"content": "x", "bank_id": "notes"}, mid=9))
        assert r.json()["error"] == {"code": -32602, "message": "Unknown tool"}
    assert "retain" not in mock.tool_calls()


async def test_token_authentication_is_always_required(make_gateway: Any, mock: Any) -> None:
    app, c = await make_gateway(TOOL_ALLOWLIST="", STATIC_KEY_TOOL_POLICY="")
    for payload in (INIT, LIST, call("recall", {"query": "x"})):
        assert (await c.post("/mcp", json=payload)).status_code == 401
        assert (await post(c, "not-a-token", payload)).status_code == 401
    assert (await c.get("/mcp")).status_code in (401, 405)
    assert mock.calls == []
    assert (await post(c, add_token(app, "tok-ok"), INIT)).status_code == 200
    assert (await c.post("/mcp", json=INIT, headers=bearer(STATIC_KEY))).status_code == 200


@pytest.mark.parametrize("missing", ["OWNER_PASSWORD_HASH", "SESSION_SECRET", "UPSTREAM_API_KEY", "PUBLIC_BASE_URL"])
def test_required_secrets_fail_fast(tmp_path: Path, missing: str) -> None:
    env = make_env(tmp_path)
    del env[missing]
    with pytest.raises(ConfigError) as err:
        Settings.from_env(env)
    assert err.value.name == missing


def test_short_static_key_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as err:
        Settings.from_env(make_env(tmp_path, STATIC_API_KEYS="short"))
    assert err.value.name == "STATIC_API_KEYS"


# ---- LMS ----
DRIVE = {
    "DRIVE_UPSTREAM_ENABLED": "true",
    "DRIVE_UPSTREAM_MCP_URL": "http://drive:8000/mcp",
    "DRIVE_UPSTREAM_TOKEN": "d" * 32,
}


def test_lms_is_off_by_default_even_with_the_drive_upstream(tmp_path: Path) -> None:
    s = default_settings(tmp_path, **DRIVE, LMS_TOOL_ALLOWLIST="lms_tugas,lms_nilai")
    assert s.lms_enabled is False and s.lms_tool_allowlist == ()


def test_lms_enabled_exposes_snapshot_tools_without_grades(tmp_path: Path) -> None:
    s = default_settings(tmp_path, **DRIVE, LMS_ENABLED="true")
    assert s.lms_tool_allowlist == ("lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status")


def test_grades_need_their_own_switch(tmp_path: Path) -> None:
    listed = {"LMS_ENABLED": "true", "LMS_TOOL_ALLOWLIST": "lms_tugas,lms_nilai"}
    assert default_settings(tmp_path, **DRIVE, **listed).lms_tool_allowlist == ("lms_tugas",)
    on = default_settings(tmp_path, **DRIVE, **listed, LMS_GRADES_ENABLED="true")
    assert on.lms_tool_allowlist == ("lms_tugas", "lms_nilai")


def test_lms_enabled_without_drive_upstream_is_ignored(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    s = default_settings(tmp_path, LMS_ENABLED="true", LMS_TOOL_ALLOWLIST="lms_tugas")
    assert s.lms_enabled is False and s.lms_tool_allowlist == () and s.drive_upstream_enabled is False
    assert "LMS_ENABLED is ignored" in caplog.text


# ---- profile bank in the default instructions ----
def test_instructions_name_the_configured_profile_bank() -> None:
    code = "from gateway.config import DEFAULT_INSTRUCTIONS as d;print('`'+__import__('gateway.config').config.PROFILE_BANK+'`' in d, len(d)<=512)"
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GERBANG_")}
    for extra, bank in (({}, "profile"), ({"GERBANG_BANK_PROFILE": "me"}, "me")):
        out = subprocess.run(
            [sys.executable, "-c", code + ";import gateway.config as g;print(g.PROFILE_BANK)"],
            env={**clean, **extra, "PYTHONPATH": str(ROOT)}, cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert out.returncode == 0, out.stderr[-300:]
        assert out.stdout.split() == ["True", "True", bank]
