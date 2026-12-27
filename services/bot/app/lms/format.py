"""Localized date formatting and notification messages (pure)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence

from app import texts
from app.i18n import t
from app.lms.models import Assignment
from app.tz import LOCAL_TZ, tz_label

def to_local(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(LOCAL_TZ)


def day_label(day: int) -> str:
    return t("prompts.DAYS")[day]


def format_date(local: datetime) -> str:
    """Absolute date such as ``Monday, 12 May 2025`` (``Senin, 12 Mei 2025`` with GERBANG_LANG=id)."""
    month = t("prompts.MONTHS")[local.month - 1]
    return f"{day_label(local.weekday())}, {local.day} {month} {local.year}"


def format_deadline(ts: int) -> str:
    local = to_local(ts)
    return f"{format_date(local)} {local:%H:%M} {tz_label(local)}"


def format_notice_item(a: Assignment) -> str:
    return texts.LMS_NOTICE_ITEM.format(
        name=a.name, course=a.course_name or "-", deadline=format_deadline(a.deadline_ts)
    )


def format_notice(stage: str, items: Sequence[Assignment]) -> str:
    """One merged message for all assignments sharing a stage."""
    if stage == "new":
        header = texts.LMS_NEW_HEADER
    else:
        header = texts.LMS_REMINDER_HEADER.format(hours=stage.removeprefix("h"))
    return "\n".join([header, *(format_notice_item(a) for a in items)])
