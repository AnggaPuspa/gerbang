"""Configured time zone (``GERBANG_TIMEZONE``, default UTC) for LMS schedule and deadlines.

Resolution order: ``GERBANG_TIMEZONE``, ``TIMEZONE``, ``TZ``. An invalid
``GERBANG_TIMEZONE`` or ``TIMEZONE`` raises at import; an invalid ``TZ`` falls back to UTC.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "UTC"


def load_zone(name: str, variable: str = "GERBANG_TIMEZONE") -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"{variable}: not a valid IANA time zone") from None


def resolve_zone_name(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    for name in ("GERBANG_TIMEZONE", "TIMEZONE"):
        raw = (env.get(name) or "").strip()
        if raw:
            load_zone(raw, name)
            return raw
    raw = (env.get("TZ") or "").strip()
    if raw:
        try:
            load_zone(raw, "TZ")
            return raw
        except ValueError:
            pass
    return DEFAULT_TIMEZONE


ZONE_NAME = resolve_zone_name()
LOCAL_TZ = load_zone(ZONE_NAME)


def tz_label(moment: datetime | None = None) -> str:
    """Short label (``UTC``, ``CET``...) of the configured zone at ``moment`` (default now)."""
    now = moment.astimezone(LOCAL_TZ) if moment is not None else datetime.now(LOCAL_TZ)
    return now.tzname() or ZONE_NAME
