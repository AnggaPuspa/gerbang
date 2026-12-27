"""LMS_* environment parsing.

LMS is off unless ``LMS_ENABLED=true``. When enabled, ``LMS_BASE_URL`` (https) and
``LMS_WS_TOKEN`` are required. Grades and assignment submission are separate opt-ins
(``LMS_GRADES_ENABLED``, ``LMS_SUBMIT_ENABLED``, both default off). A disabled
integration never stops the bot from starting.
Invalid values raise ``ConfigError`` naming the variable, never the value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit

from app.config import ConfigError, _get, _get_bool, _get_int, _get_time

DEFAULT_BASE_URL = "https://lms.example.com"
DEFAULT_DB_PATH = "/state/lms.db"
DEFAULT_MATERI_DIR = "/data/courses-materi"
DEFAULT_DOCS_DIR = "/data/courses-lms"
DEFAULT_STAGES: tuple[int, ...] = (72, 24)
MAX_STAGE_HOURS = 24 * 30
_STAGE_RE = re.compile(r"^\d+$")


@dataclass(frozen=True)
class LmsConfig:
    """Frozen LMS settings. ``token`` is a secret and never shown in ``repr``."""

    token: str = field(default="", repr=False)
    base_url: str = DEFAULT_BASE_URL
    db_path: str = DEFAULT_DB_PATH
    sync_interval_minutes: int = 60
    reminder_stages_hours: tuple[int, ...] = DEFAULT_STAGES
    quiet_start: str = "22:00"
    quiet_end: str = "06:00"
    schedule_file: str = ""
    request_timeout_seconds: int = 20
    # Phase 4: opt-in material download (default off, metadata tracking only).
    materi_download_enabled: bool = False
    materi_dir: str = DEFAULT_MATERI_DIR
    materi_max_mb: int = 20
    materi_max_per_run: int = 5
    # Hindsight sync docs (jadwal.md, ..., snapshot.json). Empty disables.
    docs_dir: str = DEFAULT_DOCS_DIR
    # Keepalive: cheap read-only call so an idle token does not lapse.
    keepalive_enabled: bool = True
    keepalive_interval_hours: int = 6
    # Sensitive features, each a separate opt-in on top of LMS_ENABLED.
    grades_enabled: bool = False
    submit_enabled: bool = False

    @property
    def keepalive_active(self) -> bool:
        return self.enabled and self.keepalive_enabled

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    @property
    def docs_enabled(self) -> bool:
        return self.docs_dir.strip().lower() not in {"off", "none", "-"}

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "LmsConfig":
        if not _get_bool(env, "LMS_ENABLED", False):
            return cls()
        token = _get(env, "LMS_WS_TOKEN")
        if not token:
            raise ConfigError("LMS_WS_TOKEN", "is required when LMS_ENABLED=true")
        raw_url = _get(env, "LMS_BASE_URL")
        if not raw_url:
            raise ConfigError("LMS_BASE_URL", "is required when LMS_ENABLED=true")
        base_url = raw_url.rstrip("/")
        parts = urlsplit(base_url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.query:
            raise ConfigError("LMS_BASE_URL", "must be an https URL without credentials")
        return cls(
            token=token,
            base_url=base_url,
            db_path=_get(env, "LMS_DB_PATH", DEFAULT_DB_PATH),
            sync_interval_minutes=_get_int(
                env, "LMS_SYNC_INTERVAL_MINUTES", 60, minimum=5, maximum=1440
            ),
            reminder_stages_hours=_parse_stages(
                _get(env, "LMS_REMINDER_STAGES_HOURS", "72,24")
            ),
            quiet_start=_get_time(env, "LMS_QUIET_START", "22:00"),
            quiet_end=_get_time(env, "LMS_QUIET_END", "06:00"),
            schedule_file=_get(env, "LMS_SCHEDULE_FILE"),
            request_timeout_seconds=_get_int(
                env, "LMS_REQUEST_TIMEOUT_SECONDS", 20, minimum=1, maximum=120
            ),
            materi_download_enabled=_get_bool(env, "LMS_MATERI_DOWNLOAD_ENABLED", False),
            materi_dir=_get(env, "LMS_MATERI_DIR", DEFAULT_MATERI_DIR),
            materi_max_mb=_get_int(env, "LMS_MATERI_MAX_MB", 20, minimum=1, maximum=100),
            materi_max_per_run=_get_int(env, "LMS_MATERI_MAX_PER_RUN", 5, minimum=1, maximum=50),
            docs_dir=_get(env, "LMS_DOCS_DIR", DEFAULT_DOCS_DIR),
            keepalive_enabled=_get_bool(env, "LMS_KEEPALIVE_ENABLED", True),
            keepalive_interval_hours=_get_int(
                env, "LMS_KEEPALIVE_INTERVAL_HOURS", 6, minimum=1, maximum=168
            ),
            grades_enabled=_get_bool(env, "LMS_GRADES_ENABLED", False),
            submit_enabled=_get_bool(env, "LMS_SUBMIT_ENABLED", False),
        )


def _parse_stages(raw: str) -> tuple[int, ...]:
    """Parse ``"72,24"`` into descending unique hours; empty string means no reminders."""
    if raw.strip().lower() in {"none", "off", "-"}:
        return ()
    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if not _STAGE_RE.match(part):
            raise ConfigError("LMS_REMINDER_STAGES_HOURS", "must be comma-separated hours")
        hours = int(part)
        if not 1 <= hours <= MAX_STAGE_HOURS:
            raise ConfigError("LMS_REMINDER_STAGES_HOURS", "hours out of range")
        values.add(hours)
    return tuple(sorted(values, reverse=True))
