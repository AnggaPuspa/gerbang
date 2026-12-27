"""Configured time zone (``GERBANG_TIMEZONE``, default UTC) and its display label.

Resolution order: ``GERBANG_TIMEZONE``, ``TIMEZONE``, ``TZ``. An invalid
``GERBANG_TIMEZONE`` or ``TIMEZONE`` raises at import (fail fast); an invalid ``TZ``
(it is also a libc variable) falls back to UTC.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "UTC"


def resolve_zone_name(env: Mapping[str, str] | None = None) -> str:
    """Name of the configured IANA zone, validated."""
    env = os.environ if env is None else env
    for name in ("GERBANG_TIMEZONE", "TIMEZONE"):
        raw = (env.get(name) or "").strip()
        if raw:
            load_zone(raw, variable=name)
            return raw
    raw = (env.get("TZ") or "").strip()
    if raw:
        try:
            load_zone(raw, variable="TZ")
            return raw
        except ValueError:
            pass
    return DEFAULT_TIMEZONE


def load_zone(name: str, *, variable: str = "GERBANG_TIMEZONE") -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"{variable}: not a valid IANA time zone") from None


def zone_label(zone: ZoneInfo | timezone, moment: datetime | None = None) -> str:
    """Short label for ``zone`` at ``moment``, e.g. ``UTC`` or ``CEST``."""
    now = moment.astimezone(zone) if moment is not None else datetime.now(zone)
    return now.tzname() or str(zone)


def static_label(zone: ZoneInfo) -> str:
    """Label that is safe to bake into a fixed string.

    Zones with a stable abbreviation (UTC, most of Asia) use it. Zones whose
    abbreviation changes with daylight saving use the IANA name instead.
    """
    jan = datetime(2026, 1, 15, tzinfo=zone).tzname()
    jul = datetime(2026, 7, 15, tzinfo=zone).tzname()
    if jan and jan == jul and not jan.startswith(("+", "-")):
        return jan
    return zone.key if isinstance(zone, ZoneInfo) else str(zone)


ZONE_NAME = resolve_zone_name()
LOCAL_TZ = load_zone(ZONE_NAME)
TZ_LABEL = static_label(LOCAL_TZ)


def tz_label(moment: datetime | None = None) -> str:
    """Label of the configured zone at ``moment`` (now when omitted)."""
    return zone_label(LOCAL_TZ, moment)
