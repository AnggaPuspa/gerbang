"""Agent configuration built from ``Settings``. Keys are never shown in repr."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.config import Settings

PROVIDER_ORDER: tuple[str, ...] = ("llm", "nim", "openrouter", "deepseek", "gemini", "groq")
DEFAULT_TIMEOUT = 45.0


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    base_url: str
    api_key: str = field(default="", repr=False)
    model: str = ""
    vision: bool = False
    timeout: float = DEFAULT_TIMEOUT  # read timeout in seconds, further capped by the deadline

    @property
    def usable(self) -> bool:
        return bool(self.api_key and self.model)


@dataclass(frozen=True)
class AgentConfig:
    provider_specs: tuple[ProviderSpec, ...] = ()
    max_steps: int = 6
    max_tool_calls: int = 8
    timeout_seconds: int = 90
    tool_timeout_seconds: int = 20
    tool_output_chars: int = 6000
    rpm_limit: int = 20
    auth_cooldown_seconds: int = 900
    thinking: bool = False
    context_turns: int = 8
    # Phase 7 harness switches. Only tool_filter has an env var (AGENT_TOOL_FILTER);
    # the rest exist so evals can measure the old behavior.
    tool_filter: bool = True
    loop_guard: bool = True
    verify_answers: bool = True
    primer: bool = True
    context_idle_hours: int = 12
    summary_ttl_hours: int = 72
    routine_max_steps: int = 6
    routine_timeout_seconds: int = 120
    mcp_server_url: str = ""
    mcp_auth_token: str = field(default="", repr=False)
    mcp_tools_ttl_seconds: int = 300
    mcp_max_response_bytes: int = 262_144

    @property
    def enabled(self) -> bool:
        """True when at least one provider has a key and a model."""
        return any(p.usable for p in self.provider_specs)

    @property
    def mcp_enabled(self) -> bool:
        return bool(self.mcp_server_url)

    def providers(self) -> list[ProviderSpec]:
        """All provider specs in the configured order."""
        return list(self.provider_specs)

    def usable_providers(self) -> list[ProviderSpec]:
        """Providers that have both a key and a model, in configured order."""
        return [p for p in self.provider_specs if p.usable]

    @classmethod
    def from_settings(cls, s: Settings) -> "AgentConfig":
        fb = float(s.agent_fallback_timeout_seconds)
        openrouter_key = s.openrouter_api_keys[0] if s.openrouter_api_keys else ""
        available = {
            "llm": ProviderSpec(
                "llm", s.llm_base_url, s.llm_api_key, s.llm_model, s.llm_vision, fb
            ),
            "nim": ProviderSpec(
                "nim", s.nvidia_base_url, s.nvidia_api_key, s.nvidia_model, True,
                float(s.agent_nim_timeout_seconds),
            ),
            "openrouter": ProviderSpec(
                "openrouter", s.openrouter_base_url, openrouter_key,
                s.agent_openrouter_model, False, fb,
            ),
            "deepseek": ProviderSpec(
                "deepseek", s.deepseek_base_url, s.deepseek_api_key,
                s.deepseek_model, False, fb,
            ),
            "gemini": ProviderSpec(
                "gemini", s.gemini_base_url, s.gemini_api_key, s.gemini_model, True, fb
            ),
            "groq": ProviderSpec(
                "groq", s.groq_base_url, s.groq_api_key, s.groq_model, s.groq_vision, fb
            ),
        }
        specs = (
            ()
            if s.ai_enabled is False
            else tuple(available[n] for n in s.agent_provider_order)
        )
        return cls(
            provider_specs=specs,
            max_steps=s.agent_max_steps,
            max_tool_calls=s.agent_max_tool_calls,
            timeout_seconds=s.agent_timeout_seconds,
            tool_timeout_seconds=s.agent_tool_timeout_seconds,
            tool_output_chars=s.agent_tool_output_chars,
            rpm_limit=s.agent_rpm_limit,
            auth_cooldown_seconds=s.agent_auth_cooldown_seconds,
            thinking=s.agent_thinking,
            tool_filter=s.agent_tool_filter,
            context_turns=s.agent_context_turns,
            context_idle_hours=s.agent_context_idle_hours,
            summary_ttl_hours=s.session_summary_ttl_hours,
            routine_max_steps=s.agent_routine_max_steps,
            routine_timeout_seconds=s.agent_routine_timeout_seconds,
            mcp_server_url=s.mcp_server_url,
            mcp_auth_token=s.mcp_auth_token,
            mcp_tools_ttl_seconds=s.mcp_tools_ttl_seconds,
            mcp_max_response_bytes=s.mcp_max_response_bytes,
        )
