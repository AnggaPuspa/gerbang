"""Alert dedupe, silence and recovery (requirements 10.6-10.9).

State per ``check_key`` lives in ``alert_state``. A check triggers an alert when
it starts failing, when its fingerprint changes, or when the same fingerprint
was last sent at least ``cooldown_minutes`` ago. A check that goes from failing
to healthy triggers one recovery message. Healthy runs send nothing.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Sequence

from app import texts
from app.monitor.health import CheckResult
from app.store import LOCAL_TZ, Store, to_local_iso

logger = logging.getLogger(__name__)

MAX_ITEMS_SHOWN = 10


@dataclass(frozen=True)
class AlertPlan:
    alert: str | None = None
    recovery: str | None = None


def fingerprint(result: CheckResult) -> str:
    """Hash of the sorted failing item identifiers (details if there are none)."""
    basis = sorted(set(result.items)) or [result.details]
    return hashlib.sha256("\n".join(basis).encode("utf-8")).hexdigest()[:16]


def _cooldown_elapsed(last_sent_at: str | None, now: datetime, cooldown_minutes: int) -> bool:
    if not last_sent_at:
        return True
    try:
        last = datetime.fromisoformat(last_sent_at)
    except ValueError:
        return True
    return now - last >= timedelta(minutes=max(0, cooldown_minutes))


def format_alert(failing: Sequence[CheckResult], now: datetime) -> str:
    lines = [texts.ALERT_HEADER.format(time=now.astimezone(LOCAL_TZ).strftime("%H:%M"))]
    for r in failing[:MAX_ITEMS_SHOWN]:
        lines.append(texts.ALERT_ITEM.format(details=r.details or r.check_key))
    if len(failing) > MAX_ITEMS_SHOWN:
        lines.append(texts.ALERT_ITEM_MORE.format(count=len(failing) - MAX_ITEMS_SHOWN))
    lines.append(texts.ALERT_FOOTER)
    return "\n".join(lines)


def format_recovery(recovered: Sequence[str], still_failing: bool) -> str:
    if still_failing:
        return texts.ALERT_RECOVERED_PARTIAL.format(names=", ".join(recovered))
    return texts.ALERT_RECOVERED


def evaluate(
    store: Store, results: Sequence[CheckResult], now: datetime, cooldown_minutes: int
) -> tuple[AlertPlan, Callable[[bool, bool], None]]:
    """Decide what to send. Returns the plan and a ``commit(alert_sent, recovery_sent)``.

    ``commit`` persists state; checks whose message was not delivered keep their
    previous state so the next run retries them.
    """
    states = store.all_alert_states()
    now_iso = to_local_iso(now)
    failing = [r for r in results if not r.ok]
    needs_alert = False
    recovered: list[str] = []
    for r in failing:
        prev = states.get(r.check_key)
        if (
            prev is None
            or not prev.is_failing
            or prev.fingerprint != fingerprint(r)
            or _cooldown_elapsed(prev.last_sent_at, now, cooldown_minutes)
        ):
            needs_alert = True
    for r in results:
        prev = states.get(r.check_key)
        if r.ok and prev is not None and prev.is_failing:
            recovered.append(r.check_key)

    plan = AlertPlan(
        alert=format_alert(failing, now) if needs_alert else None,
        recovery=format_recovery(recovered, bool(failing)) if recovered else None,
    )

    def commit(alert_sent: bool, recovery_sent: bool) -> None:
        for r in results:
            prev = states.get(r.check_key)
            if r.ok:
                if prev is None:
                    continue  # nothing to track for a check never seen failing
                if prev.is_failing and not recovery_sent:
                    continue  # retry recovery next run
                store.set_alert_state(r.check_key, "", False, prev.last_sent_at, now_iso)
                continue
            fp = fingerprint(r)
            if needs_alert and not alert_sent:
                continue  # retry next run
            sent_at = now_iso if needs_alert else (prev.last_sent_at if prev else None)
            store.set_alert_state(r.check_key, fp, True, sent_at, now_iso)

    return plan, commit


async def process_results(
    store: Store,
    results: Sequence[CheckResult],
    send: Callable[[str], Awaitable[object]],
    *,
    cooldown_minutes: int,
    now: datetime,
) -> AlertPlan:
    """Apply dedupe rules, send alert/recovery via ``send``, persist state."""
    plan, commit = evaluate(store, results, now, cooldown_minutes)
    alert_sent = plan.alert is None
    recovery_sent = plan.recovery is None
    if plan.alert is not None:
        try:
            await send(plan.alert)
            alert_sent = True
        except Exception as exc:
            logger.warning("failed to send monitor alert: %s", type(exc).__name__)
    if plan.recovery is not None:
        try:
            await send(plan.recovery)
            recovery_sent = True
        except Exception as exc:
            logger.warning("failed to send monitor recovery: %s", type(exc).__name__)
    commit(alert_sent, recovery_sent)
    return plan
