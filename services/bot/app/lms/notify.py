"""Deadline notifications driven by a persistent ledger.

Ledger key: (assignment_id, stage, deadline_ts). A stage is claimed before the
message is sent and released if sending fails, so a restart or a failed send
never duplicates or loses a notice. A changed deadline changes the key and
reopens all stages. Quiet hours and snooze defer notices (nothing is claimed).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Awaitable, Callable, Protocol, Sequence

from telegram import InlineKeyboardMarkup

from app.lms.format import format_notice, to_local
from app.lms.models import Assignment
from app.lms.store import LmsStore
from app.ui import copy, kit

logger = logging.getLogger(__name__)

NEW_STAGE = "new"
SNOOZE_KEY = "snooze_until_ts"
NOTICE_SHOW = "ln:t"
NOTICE_SNOOZE = "ln:z3"


class Send(Protocol):
    """Telegram send function. Alerts call ``send(text)``; notices call ``send(text, markup)``."""

    def __call__(
        self, text: str, markup: InlineKeyboardMarkup | None = None
    ) -> Awaitable[object]: ...


def notice_markup() -> InlineKeyboardMarkup:
    """Buttons for a deadline notice (never for keepalive or token alerts)."""
    return kit.markup(
        [
            [
                kit.btn(copy.LMS_NOTICE_BTN_TUGAS, NOTICE_SHOW, style=kit.PRIMARY),
                kit.btn(copy.LMS_NOTICE_BTN_SNOOZE, NOTICE_SNOOZE),
            ]
        ]
    )


def stage_name(hours: int) -> str:
    return f"h{hours}"


@dataclass
class NoticePlan:
    """Groups to send (stage -> assignments) plus stages to mark without sending."""

    groups: dict[str, list[Assignment]] = field(default_factory=dict)
    silent: list[tuple[Assignment, str]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.groups and not self.silent


def plan_notices(
    assignments: Sequence[Assignment],
    is_claimed: Callable[[str, str, int], bool],
    now_ts: int,
    stages: Sequence[int],
) -> NoticePlan:
    """Decide which notices are due. Pure given ``is_claimed``.

    A new assignment gets one "new" notice. Reminder stages are reached when
    the time left is at most the stage hours; only the tightest reached stage
    is sent, wider ones are marked silently (so a task first seen with 10 h
    left only gets the 24 h stage, never a stale 72 h one).
    """
    plan = NoticePlan()
    for a in assignments:
        if a.deadline_ts <= now_ts:
            continue
        hours_left = (a.deadline_ts - now_ts) / 3600
        reached = [h for h in stages if hours_left <= h]
        tightest = min(reached) if reached else None
        is_new = not is_claimed(a.id, NEW_STAGE, a.deadline_ts)
        if is_new:
            plan.groups.setdefault(NEW_STAGE, []).append(a)
        for h in reached:
            stage = stage_name(h)
            if is_claimed(a.id, stage, a.deadline_ts):
                continue
            if h == tightest and not is_new:
                plan.groups.setdefault(stage, []).append(a)
            else:
                plan.silent.append((a, stage))
    return plan


def in_quiet_hours(local_now: datetime, start: str, end: str) -> bool:
    """True when the local time is inside ``start``-``end`` (may wrap midnight)."""
    s = time.fromisoformat(start)
    e = time.fromisoformat(end)
    t = local_now.timetz().replace(tzinfo=None)
    if s == e:
        return False
    if s < e:
        return s <= t < e
    return t >= s or t < e


def is_snoozed(store: LmsStore, now_ts: int) -> bool:
    raw = store.get_state(SNOOZE_KEY)
    return bool(raw and raw.isdigit() and int(raw) > now_ts)


def apply_baseline(store: LmsStore, plan: NoticePlan, now_ts: int) -> None:
    """First sync: record everything currently due without sending."""
    for stage, items in plan.groups.items():
        for a in items:
            store.claim(a.id, stage, a.deadline_ts, now_ts)
    for a, stage in plan.silent:
        store.claim(a.id, stage, a.deadline_ts, now_ts)


async def deliver(store: LmsStore, plan: NoticePlan, send: Send, now_ts: int) -> int:
    """Claim then send each merged group; release claims when sending fails."""
    for a, stage in plan.silent:
        store.claim(a.id, stage, a.deadline_ts, now_ts)
    sent = 0
    for stage in sorted(plan.groups, key=lambda s: (s != NEW_STAGE, s)):
        claimed = [
            a for a in plan.groups[stage] if store.claim(a.id, stage, a.deadline_ts, now_ts)
        ]
        if not claimed:
            continue
        try:
            await send(format_notice(stage, claimed), notice_markup())
            sent += 1
        except Exception as exc:  # noqa: BLE001 - retried on the next sync
            logger.warning("lms notice send failed: %s", type(exc).__name__)
            for a in claimed:
                store.release(a.id, stage, a.deadline_ts)
    return sent


async def notify_due(
    store: LmsStore,
    assignments: Sequence[Assignment],
    send: Send,
    *,
    now_ts: int,
    stages: Sequence[int],
    quiet_start: str,
    quiet_end: str,
    baseline: bool,
) -> int:
    """Plan and deliver. Returns the number of messages sent."""
    plan = plan_notices(assignments, store.is_claimed, now_ts, stages)
    if baseline:
        apply_baseline(store, plan, now_ts)
        return 0
    if plan.empty:
        return 0
    if is_snoozed(store, now_ts) or in_quiet_hours(to_local(now_ts), quiet_start, quiet_end):
        return 0
    return await deliver(store, plan, send, now_ts)
