"""System prompts for the personal agent (chat and routine mode) and the quiet marker.

Prompts hold no user data and no per-turn data: they are byte-stable between turns so
the provider prefix cache can reuse them. The current time moves to the dynamic tail
(app/agent/tail.py).
"""
from __future__ import annotations

from datetime import datetime

from app.agent import behavior_rules
from app.i18n import t
from app.tz import LOCAL_TZ, tz_label

QUIET = "[[DIAM]]"

_STRIP_CHARS = " \t\r\n\f\v\"'`\u201c\u201d\u2018\u2019"


def is_quiet_reply(text: str | None) -> bool:
    """True for empty text or a reply that is only the quiet marker."""
    if text is None or not text.strip():
        return True
    return text.strip(_STRIP_CHARS).casefold() == QUIET.casefold()


def format_local(now: datetime) -> str:
    """e.g. 'Monday, 5 January 2026, 08:30 UTC' (day and month names follow GERBANG_LANG). Naive datetimes are taken as the configured zone."""
    local = now.replace(tzinfo=LOCAL_TZ) if now.tzinfo is None else now.astimezone(LOCAL_TZ)
    days, months = t("prompts.DAYS"), t("prompts.MONTHS")
    return (
        f"{days[local.weekday()]}, {local.day} {months[local.month - 1]} "
        f"{local.year}, {local:%H:%M} {tz_label(local)}"
    )


ROUTINE_MAX_DOWNLOADS_HINT = 3


def chat_system_prompt() -> str:
    return t("prompts.AGENT_HEAD") + t("prompts.AGENT_CHAT_RULES") + behavior_rules.render()


def routine_system_prompt(max_downloads: int = ROUTINE_MAX_DOWNLOADS_HINT) -> str:
    return t("prompts.AGENT_HEAD") + t(
        "prompts.AGENT_ROUTINE_RULES", quiet=QUIET, max_downloads=max_downloads
    )
