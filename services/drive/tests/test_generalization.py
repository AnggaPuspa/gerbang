"""Generic defaults: LMS off, time zone, bank names (clean-environment subprocesses)."""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_write_tools import LMS_SNAPSHOT_TOOLS, payload, rpc

ROOT = Path(__file__).resolve().parents[1]
WSTOKEN = "a" * 32


def run_clean(code: str, **env: str) -> str:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GERBANG_", "TZ", "TIMEZONE"))}
    clean.update(env)
    clean["PYTHONPATH"] = str(ROOT)
    out = subprocess.run(
        [sys.executable, "-c", code], env=clean, cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr[-500:]
    return out.stdout.strip()


def tool_names(settings: Settings) -> set[str]:
    with TestClient(create_app(settings)) as c:
        return {t["name"] for t in payload(rpc(c, "tools/list", {}))["result"]["tools"]}


def test_lms_tools_are_absent_by_default(settings: Settings) -> None:
    names = tool_names(settings)
    assert not names & LMS_SNAPSHOT_TOOLS
    assert not [n for n in names if n.startswith("lms_")]


def test_lms_enabled_registers_snapshot_tools_but_not_grades(settings: Settings) -> None:
    on = replace(settings, lms_live_enabled=True)  # no token: live tools stay off
    names = tool_names(on)
    assert LMS_SNAPSHOT_TOOLS <= names and "lms_nilai" not in names


def test_lms_env_defaults_are_off() -> None:
    s = Settings.from_env({"DRIVE_MCP_TOKEN": "x" * 32, "LMS_WS_TOKEN": WSTOKEN})
    assert not s.lms_live_enabled and not s.lms_live_active and not s.lms_grades_enabled


STAMP = (
    "from datetime import datetime, timezone;"
    "from app.tz import LOCAL_TZ, tz_label;"
    "m=datetime(2026,1,1,0,0,tzinfo=timezone.utc);"
    "print(m.astimezone(LOCAL_TZ).isoformat(), tz_label(m))"
)


@pytest.mark.parametrize(
    "env,expected",
    [
        ({}, "2026-01-01T00:00:00+00:00 UTC"),
        ({"GERBANG_TIMEZONE": "Asia/Makassar"}, "2026-01-01T08:00:00+08:00 WITA"),
        ({"TZ": "Asia/Makassar"}, "2026-01-01T08:00:00+08:00 WITA"),
    ],
)
def test_timezone_default_utc_and_configurable(env, expected) -> None:
    assert run_clean(STAMP, **env) == expected


def test_invalid_timezone_fails_fast() -> None:
    out = subprocess.run(
        [sys.executable, "-c", "import app.tz"],
        env={**os.environ, "GERBANG_TIMEZONE": "Not/AZone", "PYTHONPATH": str(ROOT)},
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert out.returncode != 0 and "GERBANG_TIMEZONE" in out.stderr


def test_bank_names_default_generic_and_configurable() -> None:
    code = (
        "from app.config import PROFILE_BANK, NOTES_BANK, COURSES_BANK, FORBIDDEN_BANKS;"
        "from app.mapping import BankMapper;m=BankMapper(());"
        "print(PROFILE_BANK, NOTES_BANK, COURSES_BANK, sorted(FORBIDDEN_BANKS),"
        " m.bank_for(NOTES_BANK+'/a.md'), m.bank_for(COURSES_BANK+'/_lms/a.md'))"
    )
    assert run_clean(code) == "profile notes courses ['profile'] notes courses"
    custom = run_clean(
        code, GERBANG_BANK_PROFILE="me", GERBANG_BANK_NOTES="journal", GERBANG_BANK_COURSES="classes"
    )
    assert custom == "me journal classes ['me'] journal classes"


def test_no_default_project_banks_and_profile_bank_never_ingests(settings: Settings) -> None:
    assert Settings.from_env({"DRIVE_MCP_TOKEN": "x" * 32}).project_banks == ()
    from app.mapping import BankMapper

    assert BankMapper(("personal", "app-alpha")).project_banks == frozenset({"app-alpha"})
