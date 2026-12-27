"""Runtime configuration, read once from environment variables."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PROJECT_BANKS: tuple[str, ...] = ()
DEFAULT_ALLOWED_HOSTS = ("drive-mcp.example.com", "localhost", "127.0.0.1")

# Tags that must never be attached to ingested documents.
FORBIDDEN_TAGS = frozenset({"seed"})

MIN_TOKEN_LENGTH = 24
DEFAULT_PUBLIC_BASE_URL = "https://drive-mcp.example.com"
PREVIEW_TTL_MAX_MINUTES = 1440
# Text-like previews (text, code, csv, markdown) are loaded whole into the viewer page.
PREVIEW_TEXT_MAX_MB = 5
DEFAULT_LMS_BASE_URL = "https://lms.example.com"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
_BANK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


class ConfigError(ValueError):
    """Required configuration is missing or invalid."""


def _bank_env(variable: str, default: str) -> str:
    """Bank/folder name from the process environment, validated at import (fail fast)."""
    value = (os.environ.get(variable) or "").strip() or default
    if not _BANK_ID_RE.match(value):
        raise ConfigError(f"{variable} must be lowercase letters, digits, '-' or '_'")
    return value


# Generic names, override with GERBANG_BANK_*. Folder and bank share the name.
PROFILE_BANK = _bank_env("GERBANG_BANK_PROFILE", "profile")
NOTES_BANK = _bank_env("GERBANG_BANK_NOTES", "notes")
COURSES_BANK = _bank_env("GERBANG_BANK_COURSES", "courses")

# Banks that must never receive ingested documents, whatever the configuration says.
FORBIDDEN_BANKS = frozenset({PROFILE_BANK})


def _csv(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = env.get(name)
    if raw is None:
        return default
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _float(env: Mapping[str, str], name: str, default: float, minimum: float = 0.0) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _int(env: Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true/false, got {raw!r}")


def _public_base_url(env: Mapping[str, str]) -> str:
    raw = env.get("PUBLIC_BASE_URL", "").strip() or DEFAULT_PUBLIC_BASE_URL
    # The value is never echoed in errors: it could carry credentials by mistake.
    msg = "PUBLIC_BASE_URL must be an https URL like https://host (http only for localhost)"
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        raise ConfigError(msg) from None
    if not host or parts.username is not None or parts.password is not None:
        raise ConfigError(msg)
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ConfigError(msg)
    if parts.scheme != "https" and not (parts.scheme == "http" and host in _LOCAL_HOSTS):
        raise ConfigError(msg)
    return raw.rstrip("/")


def _lms_base_url(env: Mapping[str, str], enabled: bool) -> str:
    raw = env.get("LMS_BASE_URL", "").strip()
    if not raw:
        if enabled:
            raise ConfigError("LMS_BASE_URL is required when LMS_ENABLED=true")
        return DEFAULT_LMS_BASE_URL
    # The value is never echoed in errors: it could carry credentials by mistake.
    msg = "LMS_BASE_URL must be an https URL like https://host (no credentials, path or query)"
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        raise ConfigError(msg) from None
    if parts.scheme != "https" or not host or parts.username is not None or parts.password is not None:
        raise ConfigError(msg)
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ConfigError(msg)
    return raw.rstrip("/")


def _lms_enabled(env: Mapping[str, str]) -> bool:
    """LMS_ENABLED is the master switch (default false). LMS_LIVE_ENABLED is the old name."""
    if env.get("LMS_ENABLED", "").strip():
        return _bool(env, "LMS_ENABLED", False)
    return _bool(env, "LMS_LIVE_ENABLED", False)


def _preview_ttl(env: Mapping[str, str]) -> int:
    value = _int(env, "PREVIEW_TTL_MINUTES", 30, minimum=1)
    if value > PREVIEW_TTL_MAX_MINUTES:
        raise ConfigError(f"PREVIEW_TTL_MINUTES must be <= {PREVIEW_TTL_MAX_MINUTES}, got {value}")
    return value


def _signing_key(env: Mapping[str, str]) -> str:
    key = env.get("PREVIEW_SIGNING_KEY", "").strip()
    if key and len(key) < MIN_TOKEN_LENGTH:
        raise ConfigError(f"PREVIEW_SIGNING_KEY must be at least {MIN_TOKEN_LENGTH} characters")
    return key


def _extensions(env: Mapping[str, str]) -> tuple[str, ...]:
    from app.writer import DEFAULT_EXTENSIONS, normalize_extensions

    try:
        exts = normalize_extensions(_csv(env, "DRIVE_WRITE_EXTENSIONS", DEFAULT_EXTENSIONS))
    except ValueError as exc:
        raise ConfigError(f"DRIVE_WRITE_EXTENSIONS: {exc}") from exc
    if not exts:
        raise ConfigError("DRIVE_WRITE_EXTENSIONS must list at least one extension")
    return exts


def _upload_extensions(env: Mapping[str, str]) -> tuple[str, ...]:
    from app.writer import DEFAULT_UPLOAD_EXTENSIONS, normalize_extensions

    try:
        exts = normalize_extensions(_csv(env, "DRIVE_UPLOAD_EXTENSIONS", DEFAULT_UPLOAD_EXTENSIONS))
    except ValueError as exc:
        raise ConfigError(f"DRIVE_UPLOAD_EXTENSIONS: {exc}") from exc
    if not exts:
        raise ConfigError("DRIVE_UPLOAD_EXTENSIONS must list at least one extension")
    return exts


def validate_project_banks(banks: tuple[str, ...]) -> tuple[str, ...]:
    for bank in banks:
        if not _BANK_ID_RE.match(bank):
            raise ConfigError(f"Invalid bank id in INGEST_PROJECT_BANKS: {bank!r}")
        if bank in FORBIDDEN_BANKS or bank in FORBIDDEN_TAGS:
            raise ConfigError(f"Bank {bank!r} can never be an ingest target")
    return tuple(dict.fromkeys(banks))


def normalize_exclude_paths(entries: Iterable[str]) -> tuple[str, ...]:
    """Normalize INGEST_EXCLUDE_PATHS entries into relative prefixes without surrounding slashes."""
    out: list[str] = []
    for raw in entries:
        if "\x00" in raw:
            raise ConfigError("INGEST_EXCLUDE_PATHS must not contain NUL characters")
        parts = [p for p in raw.strip().replace("\\", "/").split("/") if p.strip()]
        if any(p.strip() == ".." for p in parts):
            raise ConfigError("INGEST_EXCLUDE_PATHS entries must not contain '..'")
        parts = [p.strip() for p in parts if p.strip() != "."]
        if parts:
            out.append("/".join(parts))
    return tuple(dict.fromkeys(out))


@dataclass(frozen=True, slots=True)
class Settings:
    # Secrets are excluded from repr so they never end up in logs or tracebacks.
    drive_mcp_token: str = field(repr=False)
    drive_root: Path = Path("/drive")
    state_db: Path = Path("/state/bridge.db")
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    allowed_origins: tuple[str, ...] = ()
    hindsight_api_url: str = ""
    hindsight_api_key: str = field(default="", repr=False)
    ingest_enabled: bool = True
    project_banks: tuple[str, ...] = DEFAULT_PROJECT_BANKS
    exclude_paths: tuple[str, ...] = ()
    debounce_seconds: float = 30.0
    scan_interval_seconds: float = 60.0
    request_interval_seconds: float = 5.0
    error_retry_seconds: float = 900.0
    max_extract_mb: float = 10.0
    hindsight_timeout_seconds: float = 30.0
    hindsight_max_retries: int = 6
    backoff_base_seconds: float = 2.0
    backoff_max_seconds: float = 120.0
    log_level: str = "INFO"
    # Write mode is OFF unless explicitly enabled; the write tools are not even registered then.
    write_enabled: bool = False
    write_max_mb: float = 1.0
    write_max_file_mb: float = 5.0
    write_extensions: tuple[str, ...] = (".md", ".txt")
    protected_paths: tuple[str, ...] = ()
    # Binary upload (PUT/POST /upload) is only served when write_enabled is true.
    upload_max_mb: float = 20.0
    upload_extensions: tuple[str, ...] = (
        ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".pdf", ".docx", ".xlsx", ".pptx",
        ".doc", ".xls", ".ppt", ".txt", ".md", ".csv",
    )

    # File preview: signed temporary links served under /p/ (no Bearer needed on those routes).
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL
    preview_enabled: bool = True
    preview_ttl_minutes: int = 30
    # Empty means: derive a subkey from drive_mcp_token (the token itself is never used raw).
    preview_signing_key: str = field(default="", repr=False)
    preview_max_mb: float = 100.0

    # LMS tools (snapshot and live read-only Moodle REST). Off unless LMS_ENABLED=true;
    # the live tools also need a token.
    lms_live_enabled: bool = False
    lms_ws_token: str = field(default="", repr=False)
    lms_base_url: str = DEFAULT_LMS_BASE_URL
    lms_grades_enabled: bool = False
    lms_live_max_attach: int = 3
    lms_live_max_mb: float = 8.0
    lms_live_text_max_chars: int = 6000
    lms_live_timeout_seconds: float = 20.0
    lms_live_concurrency: int = 2

    @property
    def lms_live_active(self) -> bool:
        """Live LMS tools are registered only when enabled and a token is present."""
        return self.lms_live_enabled and bool(self.lms_ws_token)

    @property
    def lms_live_max_bytes(self) -> int:
        return int(self.lms_live_max_mb * 1024 * 1024)

    @property
    def preview_max_bytes(self) -> int:
        return int(self.preview_max_mb * 1024 * 1024)

    @property
    def preview_text_max_bytes(self) -> int:
        return PREVIEW_TEXT_MAX_MB * 1024 * 1024

    @property
    def upload_max_bytes(self) -> int:
        return int(self.upload_max_mb * 1024 * 1024)

    @property
    def write_max_bytes(self) -> int:
        return int(self.write_max_mb * 1024 * 1024)

    @property
    def write_max_file_bytes(self) -> int:
        return int(self.write_max_file_mb * 1024 * 1024)

    @property
    def max_extract_bytes(self) -> int:
        return int(self.max_extract_mb * 1024 * 1024)

    @property
    def ingest_active(self) -> bool:
        """Auto-ingest runs only when it is enabled and Hindsight credentials are present."""
        return self.ingest_enabled and bool(self.hindsight_api_url and self.hindsight_api_key)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        token = env.get("DRIVE_MCP_TOKEN", "").strip()
        if len(token) < MIN_TOKEN_LENGTH:
            raise ConfigError(
                f"DRIVE_MCP_TOKEN is required and must be at least {MIN_TOKEN_LENGTH} characters"
            )
        lms_on = _lms_enabled(env)
        return cls(
            drive_mcp_token=token,
            drive_root=Path(env.get("DRIVE_ROOT", "/drive")),
            state_db=Path(env.get("STATE_DB", "/state/bridge.db")),
            allowed_hosts=_csv(env, "MCP_ALLOWED_HOSTS", DEFAULT_ALLOWED_HOSTS),
            allowed_origins=_csv(env, "MCP_ALLOWED_ORIGINS", ()),
            hindsight_api_url=env.get("HINDSIGHT_API_URL", "").strip().rstrip("/"),
            hindsight_api_key=env.get("HINDSIGHT_API_TENANT_API_KEY", "").strip(),
            ingest_enabled=_bool(env, "INGEST_ENABLED", True),
            project_banks=validate_project_banks(
                _csv(env, "INGEST_PROJECT_BANKS", DEFAULT_PROJECT_BANKS)
            ),
            exclude_paths=normalize_exclude_paths(_csv(env, "INGEST_EXCLUDE_PATHS", ())),
            debounce_seconds=_float(env, "INGEST_DEBOUNCE_SECONDS", 30.0),
            scan_interval_seconds=_float(env, "INGEST_SCAN_INTERVAL_SECONDS", 60.0, minimum=5.0),
            request_interval_seconds=_float(env, "INGEST_REQUEST_INTERVAL_SECONDS", 5.0),
            error_retry_seconds=_float(env, "INGEST_ERROR_RETRY_SECONDS", 900.0, minimum=10.0),
            max_extract_mb=_float(env, "MAX_EXTRACT_MB", 10.0, minimum=0.1),
            hindsight_timeout_seconds=_float(env, "HINDSIGHT_TIMEOUT_SECONDS", 30.0, minimum=1.0),
            hindsight_max_retries=_int(env, "HINDSIGHT_MAX_RETRIES", 6),
            backoff_base_seconds=_float(env, "HINDSIGHT_BACKOFF_BASE_SECONDS", 2.0, minimum=0.1),
            backoff_max_seconds=_float(env, "HINDSIGHT_BACKOFF_MAX_SECONDS", 120.0, minimum=1.0),
            log_level=env.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            write_enabled=_bool(env, "DRIVE_WRITE_ENABLED", False),
            write_max_mb=_float(env, "DRIVE_WRITE_MAX_MB", 1.0, minimum=0.001),
            write_max_file_mb=_float(env, "DRIVE_WRITE_MAX_FILE_MB", 5.0, minimum=0.001),
            write_extensions=_extensions(env),
            protected_paths=_csv(env, "DRIVE_PROTECTED_PATHS", ()),
            upload_max_mb=_float(env, "DRIVE_UPLOAD_MAX_MB", 20.0, minimum=0.001),
            upload_extensions=_upload_extensions(env),
            public_base_url=_public_base_url(env),
            preview_enabled=_bool(env, "PREVIEW_ENABLED", True),
            preview_ttl_minutes=_preview_ttl(env),
            preview_signing_key=_signing_key(env),
            preview_max_mb=_float(env, "PREVIEW_MAX_MB", 100.0, minimum=0.001),
            lms_live_enabled=lms_on,
            lms_ws_token=env.get("LMS_WS_TOKEN", "").strip(),
            lms_base_url=_lms_base_url(env, lms_on),
            lms_grades_enabled=_bool(env, "LMS_GRADES_ENABLED", False),
            lms_live_max_attach=_int(env, "LMS_LIVE_MAX_ATTACH", 3),
            lms_live_max_mb=_float(env, "LMS_LIVE_MAX_MB", 8.0, minimum=0.001),
            lms_live_text_max_chars=_int(env, "LMS_LIVE_TEXT_MAX_CHARS", 6000, minimum=100),
            lms_live_timeout_seconds=_float(env, "LMS_LIVE_TIMEOUT_SECONDS", 20.0, minimum=1.0),
            lms_live_concurrency=_int(env, "LMS_LIVE_CONCURRENCY", 2, minimum=1),
        )
