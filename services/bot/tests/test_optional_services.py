"""LMS off by default, Drive absent, AI unconfigured: the bot still starts and says why."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import main
from app.agent.config import AgentConfig
from app.agent.setup import build_agent
from app.config import ConfigError, Settings
from app.monitor.brief import build_morning_brief
from app.monitor.health import run_health_checks
from app.monitor.status import StatusData, format_status

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token", "TELEGRAM_ALLOWED_USER_ID": "1"}
LMS_ON = {
    "LMS_ENABLED": "true",
    "LMS_BASE_URL": "https://lms.example.com",
    "LMS_WS_TOKEN": "lms-token",
}
AI = {"LLM_BASE_URL": "https://llm.example.com/v1", "LLM_API_KEY": "k", "LLM_MODEL": "m"}


def env(**extra: str) -> dict[str, str]:
    return {**BASE, **extra}


def tool_names(settings: Settings) -> list[str]:
    bundle = build_agent(settings, {}, SimpleNamespace())
    assert bundle is not None
    return bundle.registry.names()


# ------------------------------------------------------------------ LMS
def test_lms_is_off_by_default_even_when_a_token_is_present():
    s = Settings.from_env(env(LMS_WS_TOKEN="lms-token", LMS_BASE_URL="https://lms.example.com"))
    assert not s.lms.enabled and not s.lms.grades_enabled and not s.lms.submit_enabled


@pytest.mark.parametrize("missing", ["LMS_BASE_URL", "LMS_WS_TOKEN"])
def test_lms_enabled_requires_base_url_and_token(missing):
    values = {k: v for k, v in LMS_ON.items() if k != missing}
    with pytest.raises(ConfigError) as err:
        Settings.from_env(env(**values))
    assert err.value.variable == missing


def test_lms_disabled_registers_no_lms_tools():
    names = tool_names(Settings.from_env(env(**AI)))
    assert not [n for n in names if n.startswith("lms_")]
    assert "memory_recall" in names


def test_lms_enabled_keeps_grades_and_submit_off_by_default():
    names = tool_names(Settings.from_env(env(**AI, **LMS_ON)))
    assert "lms_tugas" in names and "lms_pengumuman" in names
    assert "lms_nilai" not in names
    assert "lms_tugas_kumpul" not in names and "lms_tugas_cek" not in names


def test_grades_and_submit_are_separate_opt_ins():
    grades = tool_names(Settings.from_env(env(**AI, **LMS_ON, LMS_GRADES_ENABLED="true")))
    assert "lms_nilai" in grades and "lms_tugas_kumpul" not in grades
    submit = tool_names(Settings.from_env(env(**AI, **LMS_ON, LMS_SUBMIT_ENABLED="true")))
    assert "lms_tugas_kumpul" in submit and "lms_nilai" not in submit


def test_application_has_no_lms_sync_when_disabled(tmp_path):
    settings = Settings.from_env(
        env(NOTES_DIR=str(tmp_path / "n"), STATE_DB_PATH=str(tmp_path / "bot.db"))
    )
    app = main.build_application(settings)
    try:
        assert app.bot_data.get("lms_sync") is None
    finally:
        app.bot_data["store"].close()


# ------------------------------------------------------------------ Drive absent
def test_drive_settings_default_to_off():
    s = Settings.from_env(env())
    assert (s.drive_mcp_health_url, s.bridge_db_path, s.drive_root_dir) == ("", "", "")
    assert (s.mcp_server_url, s.drive_mcp_base_url) == ("", "")


def test_agent_has_no_drive_tools_without_drive():
    names = tool_names(Settings.from_env(env(**AI)))
    assert not [n for n in names if n.startswith(("drive_", "mcp_"))]


def test_health_checks_skip_the_drive_check_without_a_url():
    class Reader:
        async def health(self) -> bool:
            return True

        async def operations(self, *a, **k):
            return []

    results = asyncio.run(run_health_checks(Reader(), "", 60))
    assert results and all(r.check_key != "drive_mcp_health" for r in results)
    assert all(r.ok for r in results)


def test_status_says_drive_is_optional_and_skips_ingest_lines():
    text = format_status(
        StatusData(now=datetime(2026, 1, 1, tzinfo=timezone.utc), drive_enabled=False)
    )
    assert "tidak dipakai" in text and "Drive-MCP" not in text and "ingest" not in text.lower()


def test_brief_works_without_bridge(tmp_path):
    settings = SimpleNamespace(
        bridge_db_path="", ingest_stuck_minutes=60, github_token="", github_repos=()
    )
    store = SimpleNamespace(count_captures_on=lambda day: SimpleNamespace(captured=0, deleted=0))
    text = asyncio.run(build_morning_brief(settings=settings, store=store))
    assert isinstance(text, str) and text


# ------------------------------------------------------------------ AI unconfigured
def test_capture_only_start_without_any_ai_provider():
    s = Settings.from_env(env())
    assert s.ai_enabled is None and not s.ai_provider_ready
    assert AgentConfig.from_settings(s).enabled is False
    assert build_agent(s, {}, SimpleNamespace()) is None


def test_ai_enabled_without_provider_is_a_clear_error():
    with pytest.raises(ConfigError) as err:
        Settings.from_env(env(AI_ENABLED="true"))
    assert err.value.variable == "AI_ENABLED"
    assert "LLM_BASE_URL" in err.value.problem and "LLM_MODEL" in err.value.problem


def test_ai_enabled_with_generic_llm_provider_starts():
    s = Settings.from_env(env(AI_ENABLED="true", **AI))
    cfg = AgentConfig.from_settings(s)
    assert cfg.enabled and cfg.usable_providers()[0].name == "llm"
    assert cfg.usable_providers()[0].base_url == "https://llm.example.com/v1"
    assert "llm_api_key=[REDACTED]" in repr(s)


def test_ai_disabled_switches_the_agent_off_even_with_a_key():
    s = Settings.from_env(env(AI_ENABLED="false", **AI))
    assert AgentConfig.from_settings(s).enabled is False
    assert build_agent(s, {}, SimpleNamespace()) is None


def test_llm_base_url_is_required_with_a_key_and_validated():
    with pytest.raises(ConfigError) as err:
        Settings.from_env(env(LLM_API_KEY="k", LLM_MODEL="m"))
    assert err.value.variable == "LLM_BASE_URL"
    with pytest.raises(ConfigError):
        Settings.from_env(env(LLM_BASE_URL="ftp://x", LLM_API_KEY="k", LLM_MODEL="m"))


def test_no_vendor_default_model():
    s = Settings.from_env(env(NVIDIA_API_KEY="k"))
    assert s.nvidia_model == "" and not s.ai_provider_ready
    assert Settings.from_env(env()).hindsight_api_base_url == "http://hindsight:8888"
