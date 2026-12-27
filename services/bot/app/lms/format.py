"""Indonesian date formatting and notification messages (pure)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence
from zoneinfo import ZoneInfo

from app import texts
from app.lms.models import DAY_NAMES, Assignment

WITA = ZoneInfo("Asia/Makassar")
MONTHS = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)  # fmt: skip


def to_local(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(WITA)


def day_label(day: int) -> str:
    return DAY_NAMES[day].capitalize()


def format_date(local: datetime) -> str:
    """Absolute date such as ``Senin, 12 Mei 2025``."""
    return f"{day_label(local.weekday())}, {local.day} {MONTHS[local.month - 1]} {local.year}"


def format_deadline(ts: int) -> str:
    local = to_local(ts)
    return f"{format_date(local)} {local:%H:%M} WITA"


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
