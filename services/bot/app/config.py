"""Environment parsing and validation into a frozen ``Settings`` dataclass."""

from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Mapping

from app.tz import ZONE_NAME, resolve_zone_name

if TYPE_CHECKING:  # app.lms.config imports this module; avoid a cycle
    from app.lms.config import LmsConfig
    from app.media.config import MediaSettings

logger = logging.getLogger(__name__)

EXIT_CONFIG_ERROR = 2
TIMEZONE = ZONE_NAME
# Empty / unset / "auto" means discover banks dynamically from Hindsight.
DEFAULT_READ_BANKS: tuple[str, ...] = ()
AUTO_READ_BANKS = "auto"
# Kept for backwards compatibility; reads of ``personal`` are allowed.
FORBIDDEN_BANKS: frozenset[str] = frozenset()
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def _name_env(variable: str, default: str) -> str:
    """Bank/folder name from the process environment, validated (import time, fail fast)."""
    value = (os.environ.get(variable) or "").strip() or default
    if not _NAME_RE.match(value):
        raise ConfigError(variable, "must be lowercase letters, digits, '-' or '_'")
    return value


# Bank and top-level folder names. Generic defaults, override with GERBANG_BANK_*.
PROFILE_BANK = _name_env("GERBANG_BANK_PROFILE", "profile")
NOTES_BANK = _name_env("GERBANG_BANK_NOTES", "notes")
COURSES_BANK = _name_env("GERBANG_BANK_COURSES", "courses")
REDACTED = "[REDACTED]"
DEFAULT_CAPTURE_AUDIO_MODELS: tuple[str, ...] = (
    "openai/whisper-large-v3-turbo",
    "openai/whisper-large-v3",
)

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(Exception):
    """Invalid configuration. Names the variable, never its value."""

    def __init__(self, variable: str, problem: str) -> None:
        self.variable = variable
        self.problem = problem
        super().__init__(f"{variable}: {problem}")


def _default_lms() -> "LmsConfig":
    from app.lms.config import LmsConfig

    return LmsConfig()


def _default_media() -> "MediaSettings":
    from app.media.config import MediaSettings

    return MediaSettings()


def _split_list(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(p for p in (part.strip() for part in raw.split(",")) if p)


def _get(env: Mapping[str, str], name: str, default: str = "") -> str:
    value = env.get(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def _get_int(
    env: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    raw = _get(env, name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(name, "must be an integer") from None
    if value < minimum:
        raise ConfigError(name, f"must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigError(name, f"must be <= {maximum}")
    return value


AGENT_PROVIDER_NAMES = ("llm", "nim", "openrouter", "deepseek", "gemini", "groq")


def _get_provider_order(env: Mapping[str, str]) -> tuple[str, ...]:
    """AGENT_PROVIDER_ORDER: comma-separated provider names, no duplicates."""
    raw = _get(env, "AGENT_PROVIDER_ORDER")
    if not raw:
        return AGENT_PROVIDER_NAMES
    names = tuple(p.strip().lower() for p in raw.split(",") if p.strip())
    if not names:
        return AGENT_PROVIDER_NAMES
    if any(n not in AGENT_PROVIDER_NAMES for n in names):
        raise ConfigError("AGENT_PROVIDER_ORDER", "contains an unknown provider name")
    if len(set(names)) != len(names):
        raise ConfigError("AGENT_PROVIDER_ORDER", "contains a duplicate provider name")
    return names


def _get_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _get(env, name).lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(name, "must be a boolean (true/false)")


def _is_abs_path(value: str) -> bool:
    """Absolute on this OS, or a posix absolute path (also accepted on Windows)."""
    return os.path.isabs(value) or value.startswith("/")


def _get_abs_path(env: Mapping[str, str], name: str) -> str:
    """Empty means disabled. A set value must be an absolute path."""
    raw = _get(env, name)
    if raw and not _is_abs_path(raw):
        raise ConfigError(name, "must be an absolute path")
    return raw


def _http_origin(name: str, raw: str) -> str:
    """Validate an http(s) URL with a host; return it without a trailing slash."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(raw)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        raise ConfigError(name, "must be an http(s) URL") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ConfigError(name, "must be an http(s) URL with a host")
    if parts.username or parts.password:
        raise ConfigError(name, "must not contain credentials")
    return raw.rstrip("/")


def _http_origin_url(name: str, raw: str) -> str:
    """Like ``_http_origin`` but keeps a path (API base URLs end in ``/v1``)."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(raw)
        host = parts.hostname
    except ValueError:
        raise ConfigError(name, "must be an http(s) URL") from None
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise ConfigError(name, "must be an http(s) URL with a host and no credentials")
    return raw


def _get_drive_mcp_base_url(env: Mapping[str, str]) -> str:
    """DRIVE_MCP_BASE_URL, else the origin of MCP_SERVER_URL, else empty (upload off)."""
    from urllib.parse import urlsplit

    raw = _get(env, "DRIVE_MCP_BASE_URL")
    if raw:
        return _http_origin("DRIVE_MCP_BASE_URL", raw)
    mcp = _get(env, "MCP_SERVER_URL")
    if not mcp:
        return ""
    try:
        parts = urlsplit(mcp)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username:
            return f"{parts.scheme}://{parts.netloc}"
    except ValueError:
        pass
    return ""


def _get_time(env: Mapping[str, str], name: str, default: str) -> str:
    raw = _get(env, name, default)
    if not _TIME_RE.match(raw):
        raise ConfigError(name, "must be HH:MM (24-hour)")
    return raw


def _validate_cron(name: str, expr: str) -> str:
    fields = expr.split()
    if len(fields) != 5:
        raise ConfigError(name, "must be a 5-field cron expression")
    try:
        from apscheduler.triggers.cron import CronTrigger
    except ImportError:  # pragma: no cover - APScheduler is a runtime dependency
        return expr
    try:
        # Timezone does not affect syntax validity; UTC avoids needing tzdata here.
        CronTrigger.from_crontab(expr, timezone="UTC")
    except (ValueError, KeyError, TypeError):
        raise ConfigError(name, "invalid cron expression") from None
    return expr


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str = field(repr=False)
    allowed_user_id: int

    tz: str = TIMEZONE
    notes_dir: str = "/data/notes"
    bridge_db_path: str = ""  # empty: gerbang-drive is not deployed, ingest checks are skipped
    state_db_path: str = "/state/bot.db"

    openrouter_api_keys: tuple[str, ...] = field(default=(), repr=False)
    openrouter_models: tuple[str, ...] = ()
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_timeout_seconds: int = 30
    openrouter_cooldown_rate_limit_seconds: int = 60
    openrouter_cooldown_auth_seconds: int = 900

    hindsight_api_base_url: str = "http://hindsight:8888"
    hindsight_api_tenant_api_key: str = field(default="", repr=False)
    hindsight_read_banks: tuple[str, ...] = DEFAULT_READ_BANKS
    hindsight_auto_banks: bool = True

    drive_mcp_health_url: str = ""  # empty: skip the Drive health check
    healthcheck_enabled: bool = True
    healthcheck_cron: str = "0 9,14,19 * * 1-5"
    ingest_stuck_minutes: int = 60
    alert_cooldown_minutes: int = 360

    study_refresher_enabled: bool = True
    study_refresher_time: str = "08:00"
    morning_brief_enabled: bool = False
    morning_brief_time: str = "07:45"

    followup_max_turns: int = 5
    followup_idle_minutes: int = 15

    capture_audio_models: tuple[str, ...] = DEFAULT_CAPTURE_AUDIO_MODELS
    capture_vision_models: tuple[str, ...] = ()
    capture_audio_max_seconds: int = 600
    capture_audio_max_bytes: int = 10_485_760
    capture_image_max_bytes: int = 5_242_880
    capture_link_max_bytes: int = 2_097_152
    capture_link_max_chars: int = 8000
    capture_concurrency: int = 2
    ask_streaming_enabled: bool = True

    github_token: str = field(default="", repr=False)
    github_repos: tuple[str, ...] = ()

    lms: LmsConfig = field(default_factory=_default_lms)
    media: MediaSettings = field(default_factory=_default_media)
    nvidia_api_key: str = field(default="", repr=False)
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = ""
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    groq_api_key: str = field(default="", repr=False)
    groq_model: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_vision: bool = False
    agent_max_steps: int = 6
    agent_max_tool_calls: int = 8
    agent_timeout_seconds: int = 90
    agent_tool_timeout_seconds: int = 20
    agent_tool_output_chars: int = 6000
    agent_rpm_limit: int = 20
    agent_auth_cooldown_seconds: int = 900
    agent_thinking: bool = False
    agent_context_turns: int = 8
    agent_tool_filter: bool = True
    agent_nim_timeout_seconds: int = 120
    agent_fallback_timeout_seconds: int = 45
    agent_provider_order: tuple[str, ...] = AGENT_PROVIDER_NAMES
    # Generic OpenAI-compatible provider ("llm"): any base URL, key and model.
    llm_base_url: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = ""
    llm_vision: bool = False
    # None = auto (on when a provider is configured), True = required, False = off.
    ai_enabled: bool | None = None
    agent_openrouter_model: str = ""
    deepseek_api_key: str = field(default="", repr=False)
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = ""
    preview_button_enabled: bool = True
    agent_context_idle_hours: int = 12
    session_summary_ttl_hours: int = 72
    agent_routine_max_steps: int = 6
    agent_routine_timeout_seconds: int = 120
    mcp_server_url: str = ""
    mcp_auth_token: str = field(default="", repr=False)
    mcp_tools_ttl_seconds: int = 300
    mcp_max_response_bytes: int = 262_144

    drive_root_dir: str = ""
    drive_send_max_mb: int = 45
    drive_scan_max_entries: int = 20_000
    drive_mcp_base_url: str = ""
    drive_mcp_token: str = field(default="", repr=False)
    drive_upload_max_mb: int = 20
    drive_upload_timeout_seconds: int = 120
    course_folders_ensure_enabled: bool = True
    attachment_ttl_minutes: int = 30
    attachment_max_items: int = 10
    primer_ttl_seconds: int = 900
    snippet_max_chars: int = 1500
    snippet_pdf_pages: int = 3
    snippet_pdf_max_mb: int = 6
    lms_ondemand_max_mb: int = 45
    lms_detail_max_attach: int = 3
    lms_detail_text_max_chars: int = 6000
    lms_detail_max_mb: int = 8
    agent_routine_max_downloads: int = 3

    log_level: str = "INFO"

    def __repr__(self) -> str:
        parts: list[str] = []
        secrets = {
            "telegram_bot_token": bool(self.telegram_bot_token),
            "openrouter_api_keys": bool(self.openrouter_api_keys),
            "hindsight_api_tenant_api_key": bool(self.hindsight_api_tenant_api_key),
            "github_token": bool(self.github_token),
            "nvidia_api_key": bool(self.nvidia_api_key),
            "gemini_api_key": bool(self.gemini_api_key),
            "groq_api_key": bool(self.groq_api_key),
            "llm_api_key": bool(self.llm_api_key),
            "deepseek_api_key": bool(self.deepseek_api_key),
            "mcp_auth_token": bool(self.mcp_auth_token),
            "drive_mcp_token": bool(self.drive_mcp_token),
        }
        for name in self.__dataclass_fields__:
            if name in secrets:
                shown = REDACTED if secrets[name] else "<unset>"
                parts.append(f"{name}={shown}")
            else:
                parts.append(f"{name}={getattr(self, name)!r}")
        return f"Settings({', '.join(parts)})"

    __str__ = __repr__

    @property
    def ai_provider_ready(self) -> bool:
        """True when a provider in AGENT_PROVIDER_ORDER has both a key and a model."""
        first_or = self.openrouter_api_keys[0] if self.openrouter_api_keys else ""
        pairs = {
            "llm": (self.llm_api_key, self.llm_model),
            "nim": (self.nvidia_api_key, self.nvidia_model),
            "openrouter": (first_or, self.agent_openrouter_model),
            "deepseek": (self.deepseek_api_key, self.deepseek_model),
            "gemini": (self.gemini_api_key, self.gemini_model),
            "groq": (self.groq_api_key, self.groq_model),
        }
        return any(all(pairs[n]) for n in self.agent_provider_order)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        """Parse and validate. Raises ``ConfigError`` naming the variable only."""
        env = os.environ if env is None else env

        token = _get(env, "TELEGRAM_BOT_TOKEN")
        if not token:
            raise ConfigError("TELEGRAM_BOT_TOKEN", "is required")

        raw_uid = _get(env, "TELEGRAM_ALLOWED_USER_ID")
        if not raw_uid:
            raise ConfigError("TELEGRAM_ALLOWED_USER_ID", "is required")
        try:
            user_id = int(raw_uid)
        except ValueError:
            raise ConfigError(
                "TELEGRAM_ALLOWED_USER_ID", "must be a positive integer"
            ) from None
        if user_id <= 0:
            raise ConfigError("TELEGRAM_ALLOWED_USER_ID", "must be a positive integer")

        raw_banks = env.get("HINDSIGHT_READ_BANKS")
        auto_banks = (
            raw_banks is None
            or not str(raw_banks).strip()
            or str(raw_banks).strip().lower() == AUTO_READ_BANKS
        )
        if auto_banks:
            banks: tuple[str, ...] = ()
        else:
            banks = tuple(dict.fromkeys(_split_list(raw_banks)))
            if not banks:
                auto_banks = True

        from app.lms.config import LmsConfig
        from app.media.config import MediaSettings

        repos = _split_list(env.get("GITHUB_REPOS"))
        for repo in repos:
            if not _REPO_RE.match(repo):
                raise ConfigError("GITHUB_REPOS", "entries must look like owner/repo")

        log_level = _get(env, "LOG_LEVEL", "INFO").upper()
        if log_level not in _LOG_LEVELS:
            raise ConfigError("LOG_LEVEL", "must be a standard log level")

        cron = _validate_cron(
            "HEALTHCHECK_CRON", _get(env, "HEALTHCHECK_CRON", "0 9,14,19 * * 1-5")
        )

        llm_key = _get(env, "LLM_API_KEY")
        llm_model = _get(env, "LLM_MODEL")
        llm_url = _get(env, "LLM_BASE_URL").rstrip("/")
        if (llm_key or llm_model) and not llm_url:
            raise ConfigError("LLM_BASE_URL", "is required when LLM_API_KEY or LLM_MODEL is set")
        if llm_url:
            _http_origin_url("LLM_BASE_URL", llm_url)
        ai_raw = _get(env, "AI_ENABLED").lower()
        if ai_raw in ("", "auto"):
            ai_enabled: bool | None = None
        else:
            ai_enabled = _get_bool(env, "AI_ENABLED", True)
        try:
            tz_name = resolve_zone_name(env)
        except ValueError as exc:
            raise ConfigError(str(exc).split(":")[0], "is not a valid IANA time zone") from None

        settings = cls(
            telegram_bot_token=token,
            allowed_user_id=user_id,
            tz=tz_name,
            notes_dir=_get(env, "NOTES_DIR", "/data/notes"),
            bridge_db_path=_get(env, "BRIDGE_DB_PATH"),
            state_db_path=_get(env, "STATE_DB_PATH", "/state/bot.db"),
            openrouter_api_keys=_split_list(env.get("OPENROUTER_API_KEYS")),
            openrouter_models=_split_list(env.get("OPENROUTER_MODELS")),
            openrouter_base_url=_get(
                env, "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
            ).rstrip("/"),
            openrouter_timeout_seconds=_get_int(env, "OPENROUTER_TIMEOUT_SECONDS", 30),
            openrouter_cooldown_rate_limit_seconds=_get_int(
                env, "OPENROUTER_COOLDOWN_RATE_LIMIT_SECONDS", 60, minimum=0
            ),
            openrouter_cooldown_auth_seconds=_get_int(
                env, "OPENROUTER_COOLDOWN_AUTH_SECONDS", 900, minimum=0
            ),
            hindsight_api_base_url=_get(
                env,
                "HINDSIGHT_API_BASE_URL",
                "http://hindsight:8888",
            ).rstrip("/"),
            hindsight_api_tenant_api_key=_get(env, "HINDSIGHT_API_TENANT_API_KEY"),
            hindsight_read_banks=banks,
            hindsight_auto_banks=auto_banks,
            drive_mcp_health_url=_get(env, "DRIVE_MCP_HEALTH_URL"),
            healthcheck_enabled=_get_bool(env, "HEALTHCHECK_ENABLED", True),
            healthcheck_cron=cron,
            ingest_stuck_minutes=_get_int(env, "INGEST_STUCK_MINUTES", 60),
            alert_cooldown_minutes=_get_int(env, "ALERT_COOLDOWN_MINUTES", 360),
            study_refresher_enabled=_get_bool(env, "STUDY_REFRESHER_ENABLED", True),
            study_refresher_time=_get_time(env, "STUDY_REFRESHER_TIME", "08:00"),
            morning_brief_enabled=_get_bool(env, "MORNING_BRIEF_ENABLED", False),
            morning_brief_time=_get_time(env, "MORNING_BRIEF_TIME", "07:45"),
            followup_max_turns=_get_int(
                env, "FOLLOWUP_MAX_TURNS", 5, minimum=1, maximum=10
            ),
            followup_idle_minutes=_get_int(
                env, "FOLLOWUP_IDLE_MINUTES", 15, minimum=1, maximum=240
            ),
            capture_audio_models=(
                DEFAULT_CAPTURE_AUDIO_MODELS
                if env.get("CAPTURE_AUDIO_MODELS") is None
                else _split_list(env.get("CAPTURE_AUDIO_MODELS"))
            ),
            capture_vision_models=_split_list(env.get("CAPTURE_VISION_MODELS")),
            capture_audio_max_seconds=_get_int(
                env, "CAPTURE_AUDIO_MAX_SECONDS", 600, minimum=1, maximum=3600
            ),
            capture_audio_max_bytes=_get_int(
                env, "CAPTURE_AUDIO_MAX_BYTES", 10_485_760, minimum=1, maximum=20_971_520
            ),
            capture_image_max_bytes=_get_int(
                env, "CAPTURE_IMAGE_MAX_BYTES", 5_242_880, minimum=1, maximum=20_971_520
            ),
            capture_link_max_bytes=_get_int(
                env, "CAPTURE_LINK_MAX_BYTES", 2_097_152, minimum=1, maximum=8_388_608
            ),
            capture_link_max_chars=_get_int(
                env, "CAPTURE_LINK_MAX_CHARS", 8000, minimum=500, maximum=100_000
            ),
            capture_concurrency=_get_int(
                env, "CAPTURE_CONCURRENCY", 2, minimum=1, maximum=4
            ),
            ask_streaming_enabled=_get_bool(env, "ASK_STREAMING_ENABLED", True),
            github_token=_get(env, "GITHUB_TOKEN"),
            github_repos=repos,
            lms=LmsConfig.from_env(env),
            media=MediaSettings.from_env(env),
            nvidia_api_key=_get(env, "NVIDIA_API_KEY"),
            nvidia_base_url=_get(
                env, "NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
            ).rstrip("/"),
            nvidia_model=_get(env, "NVIDIA_MODEL"),
            gemini_api_key=_get(env, "GEMINI_API_KEY"),
            gemini_model=_get(env, "GEMINI_MODEL"),
            gemini_base_url=_get(
                env,
                "GEMINI_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai",
            ).rstrip("/"),
            groq_api_key=_get(env, "GROQ_API_KEY"),
            groq_model=_get(env, "GROQ_MODEL"),
            groq_base_url=_get(
                env, "GROQ_BASE_URL", "https://api.groq.com/openai/v1"
            ).rstrip("/"),
            groq_vision=_get_bool(env, "GROQ_VISION", False),
            agent_max_steps=_get_int(env, "AGENT_MAX_STEPS", 6, minimum=1, maximum=12),
            agent_max_tool_calls=_get_int(
                env, "AGENT_MAX_TOOL_CALLS", 8, minimum=1, maximum=20
            ),
            agent_timeout_seconds=_get_int(
                env, "AGENT_TIMEOUT_SECONDS", 90, minimum=10, maximum=300
            ),
            agent_tool_timeout_seconds=_get_int(
                env, "AGENT_TOOL_TIMEOUT_SECONDS", 20, minimum=2, maximum=120
            ),
            agent_tool_output_chars=_get_int(
                env, "AGENT_TOOL_OUTPUT_CHARS", 6000, minimum=500, maximum=20_000
            ),
            agent_rpm_limit=_get_int(env, "AGENT_RPM_LIMIT", 20, minimum=1, maximum=40),
            agent_auth_cooldown_seconds=_get_int(
                env, "AGENT_AUTH_COOLDOWN_SECONDS", 900, minimum=0
            ),
            agent_thinking=_get_bool(env, "AGENT_THINKING", False),
            agent_tool_filter=_get_bool(env, "AGENT_TOOL_FILTER", True),
            agent_nim_timeout_seconds=_get_int(
                env, "AGENT_NIM_TIMEOUT_SECONDS", 120, minimum=10, maximum=600
            ),
            agent_fallback_timeout_seconds=_get_int(
                env, "AGENT_FALLBACK_TIMEOUT_SECONDS", 45, minimum=5, maximum=300
            ),
            agent_provider_order=_get_provider_order(env),
            agent_openrouter_model=_get(env, "AGENT_OPENROUTER_MODEL"),
            llm_base_url=llm_url,
            llm_api_key=llm_key,
            llm_model=llm_model,
            llm_vision=_get_bool(env, "LLM_VISION", False),
            ai_enabled=ai_enabled,
            deepseek_api_key=_get(env, "DEEPSEEK_API_KEY"),
            deepseek_base_url=_get(
                env, "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
            ).rstrip("/"),
            deepseek_model=_get(env, "DEEPSEEK_MODEL"),
            preview_button_enabled=_get_bool(env, "PREVIEW_BUTTON_ENABLED", True),
            agent_context_turns=_get_int(
                env, "AGENT_CONTEXT_TURNS", 8, minimum=0, maximum=20
            ),
            agent_context_idle_hours=_get_int(
                env, "AGENT_CONTEXT_IDLE_HOURS", 12, minimum=1, maximum=168
            ),
            session_summary_ttl_hours=_get_int(
                env, "SESSION_SUMMARY_TTL_HOURS", 72, minimum=1, maximum=720
            ),
            agent_routine_max_steps=_get_int(
                env, "AGENT_ROUTINE_MAX_STEPS", 6, minimum=1, maximum=12
            ),
            agent_routine_timeout_seconds=_get_int(
                env, "AGENT_ROUTINE_TIMEOUT_SECONDS", 120, minimum=10, maximum=600
            ),
            mcp_server_url=_get(env, "MCP_SERVER_URL"),
            mcp_auth_token=_get(env, "MCP_AUTH_TOKEN"),
            mcp_tools_ttl_seconds=_get_int(
                env, "MCP_TOOLS_TTL_SECONDS", 300, minimum=1, maximum=86_400
            ),
            mcp_max_response_bytes=_get_int(
                env, "MCP_MAX_RESPONSE_BYTES", 262_144, minimum=1024, maximum=8_388_608
            ),
            drive_root_dir=_get_abs_path(env, "DRIVE_ROOT_DIR"),
            drive_send_max_mb=_get_int(env, "DRIVE_SEND_MAX_MB", 45, minimum=1, maximum=49),
            drive_scan_max_entries=_get_int(
                env, "DRIVE_SCAN_MAX_ENTRIES", 20_000, minimum=1000, maximum=200_000
            ),
            drive_mcp_base_url=_get_drive_mcp_base_url(env),
            drive_mcp_token=_get(env, "DRIVE_MCP_TOKEN") or _get(env, "MCP_AUTH_TOKEN"),
            drive_upload_max_mb=_get_int(
                env, "DRIVE_UPLOAD_MAX_MB", 20, minimum=1, maximum=20
            ),
            drive_upload_timeout_seconds=_get_int(
                env, "DRIVE_UPLOAD_TIMEOUT_SECONDS", 120, minimum=10, maximum=900
            ),
            course_folders_ensure_enabled=_get_bool(env, "COURSE_FOLDERS_ENSURE_ENABLED", True),
            attachment_ttl_minutes=_get_int(
                env, "ATTACHMENT_TTL_MINUTES", 30, minimum=1, maximum=240
            ),
            attachment_max_items=_get_int(
                env, "ATTACHMENT_MAX_ITEMS", 10, minimum=1, maximum=30
            ),
            primer_ttl_seconds=_get_int(
                env, "PRIMER_TTL_SECONDS", 900, minimum=30, maximum=86400
            ),
            snippet_max_chars=_get_int(
                env, "SNIPPET_MAX_CHARS", 1500, minimum=200, maximum=6000
            ),
            snippet_pdf_pages=_get_int(env, "SNIPPET_PDF_PAGES", 3, minimum=1, maximum=5),
            snippet_pdf_max_mb=_get_int(env, "SNIPPET_PDF_MAX_MB", 6, minimum=1, maximum=12),
            lms_ondemand_max_mb=_get_int(
                env, "LMS_ONDEMAND_MAX_MB", 45, minimum=1, maximum=100
            ),
            lms_detail_max_attach=_get_int(
                env, "LMS_TUGAS_DETAIL_MAX_ATTACH", 3, minimum=1, maximum=5
            ),
            lms_detail_text_max_chars=_get_int(
                env, "LMS_TUGAS_DETAIL_TEXT_MAX_CHARS", 6000, minimum=500, maximum=20000
            ),
            lms_detail_max_mb=_get_int(env, "LMS_TUGAS_DETAIL_MAX_MB", 8, minimum=1, maximum=20),
            agent_routine_max_downloads=_get_int(
                env, "AGENT_ROUTINE_MAX_DOWNLOADS", 3, minimum=0, maximum=20
            ),
            log_level=log_level,
        )
        if ai_enabled and not settings.ai_provider_ready:
            raise ConfigError(
                "AI_ENABLED",
                "is true but no AI provider is configured: set LLM_BASE_URL, LLM_API_KEY and "
                "LLM_MODEL (or leave AI_ENABLED unset to run capture-only)",
            )
        return settings


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load settings; on invalid config log the variable name and exit with code 2."""
    try:
        return Settings.from_env(env)
    except ConfigError as exc:
        # Only the variable name and a generic problem; never the value.
        logging.basicConfig(level=logging.ERROR)
        logger.error("Invalid configuration: %s %s", exc.variable, exc.problem)
        sys.exit(EXIT_CONFIG_ERROR)
