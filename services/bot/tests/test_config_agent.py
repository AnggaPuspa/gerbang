"""Agent settings: defaults, ranges, invalid values, enabled flag, secrets."""
from __future__ import annotations

import logging

import pytest

from app.agent.config import AgentConfig
from app.config import ConfigError, Settings
from app.logging_setup import RedactionFilter, collect_secrets

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token-xyz", "TELEGRAM_ALLOWED_USER_ID": "42"}


def env(**extra: str) -> dict[str, str]:
    return {**BASE, **extra}


def test_defaults():
    s = Settings.from_env(env())
    assert s.nvidia_api_key == ""
    assert s.nvidia_base_url == "https://integrate.api.nvidia.com/v1"
    assert s.nvidia_model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert s.gemini_model == ""
    assert s.gemini_base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert s.groq_base_url == "https://api.groq.com/openai/v1"
    assert s.groq_vision is False
    assert (s.agent_max_steps, s.agent_max_tool_calls) == (6, 8)
    assert (s.agent_timeout_seconds, s.agent_tool_timeout_seconds) == (90, 20)
    assert s.agent_tool_output_chars == 6000
    assert s.agent_rpm_limit == 20
    assert s.agent_auth_cooldown_seconds == 900
    assert s.agent_thinking is False
    assert (s.agent_context_turns, s.agent_context_idle_hours) == (8, 12)
    assert (s.agent_routine_max_steps, s.agent_routine_timeout_seconds) == (6, 120)
    assert s.mcp_server_url == "" and s.mcp_auth_token == ""
    assert s.mcp_tools_ttl_seconds == 300
    assert s.mcp_max_response_bytes == 262144


RANGES = [
    ("AGENT_MAX_STEPS", 1, 12),
    ("AGENT_MAX_TOOL_CALLS", 1, 20),
    ("AGENT_TIMEOUT_SECONDS", 10, 300),
    ("AGENT_TOOL_TIMEOUT_SECONDS", 2, 120),
    ("AGENT_TOOL_OUTPUT_CHARS", 500, 20000),
    ("AGENT_RPM_LIMIT", 1, 40),
    ("AGENT_CONTEXT_TURNS", 0, 20),
    ("AGENT_CONTEXT_IDLE_HOURS", 1, 168),
]


@pytest.mark.parametrize("name,low,high", RANGES)
def test_range_bounds(name, low, high):
    Settings.from_env(env(**{name: str(low)}))
    Settings.from_env(env(**{name: str(high)}))
    for bad in (low - 1, high + 1):
        with pytest.raises(ConfigError) as exc:
            Settings.from_env(env(**{name: str(bad)}))
        assert exc.value.variable == name


@pytest.mark.parametrize(
    "name", [n for n, _, _ in RANGES] + ["AGENT_AUTH_COOLDOWN_SECONDS", "MCP_TOOLS_TTL_SECONDS"]
)
def test_invalid_integer_names_variable_not_value(name):
    with pytest.raises(ConfigError) as exc:
        Settings.from_env(env(**{name: "s3cr3t-bad"}))
    assert exc.value.variable == name
    assert name in str(exc.value)
    assert "s3cr3t-bad" not in str(exc.value)


@pytest.mark.parametrize("name", ["GROQ_VISION", "AGENT_THINKING"])
def test_invalid_bool(name):
    with pytest.raises(ConfigError) as exc:
        Settings.from_env(env(**{name: "maybe-leak"}))
    assert exc.value.variable == name
    assert "maybe-leak" not in str(exc.value)


def test_disabled_when_no_key():
    cfg = AgentConfig.from_settings(Settings.from_env(env()))
    assert cfg.enabled is False
    assert [p.name for p in cfg.providers()] == ["nim", "openrouter", "deepseek", "gemini", "groq"]


def test_nim_key_enables_with_default_model():
    cfg = AgentConfig.from_settings(Settings.from_env(env(NVIDIA_API_KEY="nv-key")))
    assert cfg.enabled is True
    assert cfg.providers()[0].model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert cfg.providers()[0].vision is True


def test_gemini_key_without_model_is_disabled():
    cfg = AgentConfig.from_settings(Settings.from_env(env(GEMINI_API_KEY="gm-key")))
    assert cfg.enabled is False
    assert cfg.usable_providers() == []


def test_gemini_key_with_model_enabled():
    cfg = AgentConfig.from_settings(
        Settings.from_env(env(GEMINI_API_KEY="gm-key", GEMINI_MODEL="gemini-x"))
    )
    assert cfg.enabled is True
    assert [p.name for p in cfg.usable_providers()] == ["gemini"]


def test_model_without_key_is_disabled():
    cfg = AgentConfig.from_settings(Settings.from_env(env(GROQ_MODEL="llama")))
    assert cfg.enabled is False


def test_groq_vision_flag():
    off = AgentConfig.from_settings(Settings.from_env(env(GROQ_API_KEY="k", GROQ_MODEL="m")))
    on = AgentConfig.from_settings(
        Settings.from_env(env(GROQ_API_KEY="k", GROQ_MODEL="m", GROQ_VISION="true"))
    )
    assert off.providers()[4].vision is False
    assert on.providers()[4].vision is True


def test_provider_order_and_limits_pass_through():
    cfg = AgentConfig.from_settings(
        Settings.from_env(
            env(
                AGENT_MAX_STEPS="3",
                AGENT_RPM_LIMIT="10",
                AGENT_THINKING="true",
                MCP_SERVER_URL="http://drive-mcp:8000/mcp",
                MCP_AUTH_TOKEN="mcp-secret-token",
            )
        )
    )
    assert [p.name for p in cfg.providers()] == ["nim", "openrouter", "deepseek", "gemini", "groq"]
    assert (cfg.max_steps, cfg.rpm_limit, cfg.thinking) == (3, 10, True)
    assert cfg.mcp_enabled and cfg.mcp_server_url == "http://drive-mcp:8000/mcp"
    assert cfg.mcp_auth_token == "mcp-secret-token"


SECRETS = {
    "NVIDIA_API_KEY": "nv-SECRET-111",
    "GEMINI_API_KEY": "gm-SECRET-222",
    "GROQ_API_KEY": "gq-SECRET-333",
    "MCP_AUTH_TOKEN": "mcp-SECRET-444",
}


def test_repr_and_str_hide_secrets():
    s = Settings.from_env(env(**SECRETS))
    cfg = AgentConfig.from_settings(s)
    for obj in (s, cfg):
        for text in (repr(obj), str(obj)):
            for value in SECRETS.values():
                assert value not in text
    assert "[REDACTED]" in repr(s)


def test_secrets_collected_and_redacted_in_logs():
    s = Settings.from_env(env(**SECRETS))
    collected = collect_secrets(s)
    for value in SECRETS.values():
        assert value in collected
    flt = RedactionFilter(collected)
    record = logging.LogRecord(
        "x", logging.ERROR, __file__, 1, "failed with %s and %s", (SECRETS["NVIDIA_API_KEY"], SECRETS["MCP_AUTH_TOKEN"]), None
    )
    flt.filter(record)
    out = record.getMessage()
    for value in SECRETS.values():
        assert value not in out
