"""Routine data model, constants and validation (Requirements 9.1-9.5, 9.10, 31.8).

Pure module: no I/O, no clock, no Telegram.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum
from typing import Iterable, Literal
from zoneinfo import ZoneInfo

# Routine constants (Requirement 31.8).
MAX_ROUTINES = 20                  # routines that are not `done` (9.7, 9.11)
DRAFT_TTL_SECONDS = 60 * 60        # an unsaved draft expires after 60 minutes
PROMPT_TTL_SECONDS = 60 * 60       # an Edit_Prompt is valid for 60 minutes
RECURRING_GRACE_SECONDS = 15 * 60  # a recurring routine still runs up to 15 minutes late
ONCE_GRACE_SECONDS = 24 * 60 * 60  # a one-time routine still runs up to 24 hours late

NAME_MAX_LEN = 60                  # 9.1
PURPOSE_MAX_LEN = 1000             # 9.1


class RoutineKind(str, Enum):
    REMINDER = "reminder"
    MEMORY = "memory"
    STUDY = "study"
    BRIEF = "brief"
    LMS = "lms"
    AGENT = "agent"


class RoutineStatus(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    DONE = "done"


class ScheduleKind(str, Enum):
    ONCE = "once"
    DAILY = "daily"
    WEEKLY = "weekly"


class ScopeKind(str, Enum):
    ALL = "all"
    LIST = "list"
    NONE = "none"


class DraftState(str, Enum):
    OPEN = "open"
    SAVED = "saved"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class ScheduleSpec:
    kind: Literal["once", "daily", "weekly"]
    tz: str                                   # IANA zone name
    time: time                                # naive local wall time, minute precision
    date: date | None = None                  # once only
    weekdays: frozenset[int] = frozenset()    # weekly only, 0 = Monday


@dataclass(frozen=True)
class BankScope:
    kind: Literal["all", "list", "none"]
    banks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Routine:
    id: int
    name: str
    kind: Literal["reminder", "memory", "study", "brief", "lms", "agent"]
    schedule: ScheduleSpec
    purpose: str
    scope: BankScope
    status: Literal["active", "paused", "done"]
    next_run_at: datetime | None = None
    last_run_at: datetime | None = None
    last_result: str | None = None


@dataclass(frozen=True)
class RoutineDraft:
    id: str
    name: str
    kind: Literal["reminder", "memory", "study", "brief", "lms", "agent"]
    schedule: ScheduleSpec
    purpose: str
    scope: BankScope
    state: Literal["open", "saved", "cancelled"] = "open"
    card_message_id: int | None = None
    routine_id: int | None = None
    created_at: int = 0
    updated_at: int = 0


def _schedule_problems(spec: ScheduleSpec) -> list[str]:
    problems: list[str] = []
    if spec.kind not in ("once", "daily", "weekly"):
        return ["schedule_kind"]
    try:
        ZoneInfo(spec.tz)
    except Exception:
        problems.append("timezone")
    if spec.kind == "weekly":
        if not spec.weekdays or not all(
            isinstance(d, int) and 0 <= d <= 6 for d in spec.weekdays
        ):
            problems.append("weekdays")
    elif spec.weekdays:
        problems.append("weekdays")
    if spec.kind == "once":
        if spec.date is None:
            problems.append("date")
    elif spec.date is not None:
        problems.append("date")
    return problems


def validate_routine(
    name: str,
    kind: str,
    schedule: ScheduleSpec,
    purpose: str,
    scope: BankScope,
    known_banks: Iterable[str] | None = None,
) -> list[str]:
    """Return the list of rule violations; an empty list means valid.

    Codes: name, purpose, kind, scope, schedule_kind, timezone, weekdays, date.
    If `known_banks` is given, bank ids in a `list` scope must be among them;
    otherwise they only have to be non-empty strings.
    """
    problems: list[str] = []
    if not (1 <= len(name) <= NAME_MAX_LEN):
        problems.append("name")
    if len(purpose) > PURPOSE_MAX_LEN:
        problems.append("purpose")

    if kind in ("reminder", "agent"):
        if scope.kind != "none" or scope.banks:
            problems.append("scope")
        if not purpose.strip():
            problems.append("purpose")
    elif kind == "memory":
        if not purpose.strip():
            problems.append("purpose")
        if scope.kind == "all":
            if scope.banks:
                problems.append("scope")
        elif scope.kind == "list":
            valid = set(known_banks) if known_banks is not None else None
            if not scope.banks or any(
                not isinstance(b, str) or not b or (valid is not None and b not in valid)
                for b in scope.banks
            ):
                problems.append("scope")
        else:
            problems.append("scope")
    elif kind in ("study", "brief", "lms"):
        if purpose != "":
            problems.append("purpose")
        if scope.kind != "none" or scope.banks:
            problems.append("scope")
    else:
        problems.append("kind")

    problems.extend(_schedule_problems(schedule))
    # Keep order, drop duplicates.
    return list(dict.fromkeys(problems))
