"""Routine engine: tick, claim, enqueue, session sweep and housekeeping.

Requirements 14.1-14.3, 19.1-19.6, 25.3-25.5.

The engine never sends routine results itself. It hands each claimed
occurrence to an injected runner (built in task 13.7) and records skipped and
missed occurrences. It takes a ``Clock`` and never calls ``datetime.now()``.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Protocol

from app import texts
from app.clock import Clock
from app.routines.model import Routine
from app.routines.repo import RoutineRepo
from app.routines.schedule import classify_lateness
from app.store import Store
from app.agent import context as agent_context
from app.agent import pending as agent_pending
from app.ui.prompts import purge_prompts

log = logging.getLogger(__name__)


class RunnerPort(Protocol):
    """What the engine needs from the runner (implemented in task 13.7)."""

    def enqueue(
        self, routine: Routine, scheduled_at: datetime, late_seconds: int, late_marked: bool
    ) -> None:
        """Queue one claimed occurrence. Must not block."""
        ...

    def enqueue_missed_notice(self, routine: Routine, scheduled_at: datetime) -> None:
        """Queue the single notice for a missed once routine. Must not block."""
        ...


class RoutineEngine:
    def __init__(
        self,
        repo: RoutineRepo,
        store: Store,
        runner: RunnerPort,
        bot,
        chat_id: int,
        clock: Clock,
        followup_idle_minutes: int,
    ) -> None:
        self._repo = repo
        self._store = store
        self._runner = runner
        self._bot = bot
        self._chat_id = chat_id
        self._clock = clock
        self._idle = followup_idle_minutes
        self._lock = asyncio.Lock()

    # ----------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Mark leftover claimed runs failed ('interrupted'), then run one tick."""
        async with self._lock:
            self._repo.mark_interrupted_runs(self._clock.now())
        await self.tick()

    async def tick(self, now: datetime | None = None) -> None:
        """One pass under a single lock so ticks never overlap (19.1)."""
        async with self._lock:
            now = now or self._clock.now()
            self._process_due(now)
            await self._sweep_sessions(now)
            self._housekeeping(now)

    # ----------------------------------------------------------------- due work

    def _process_due(self, now: datetime) -> None:
        # due_routines returns each routine at most once, so at most one
        # occurrence per routine is claimed per tick (19.4).
        for routine in self._repo.due_routines(now):
            try:
                self._process_one(routine, now)
            except Exception as exc:  # one routine must not stop the others
                log.error("routine tick failed type=%s", type(exc).__name__)

    def _process_one(self, routine: Routine, now: datetime) -> None:
        scheduled = routine.next_run_at
        if scheduled is None:
            return
        late = max(0, int((now - scheduled).total_seconds()))
        decision = classify_lateness(routine.schedule.kind, late)
        state = {
            "run": "claimed",
            "run_late": "claimed",
            "skip": "skipped",
            "missed_notice": "missed",
        }[decision]
        claim = self._repo.claim_occurrence(routine.id, scheduled, now, state=state)
        if claim is None:
            return  # lost the claim: already handled
        if decision == "run":
            self._runner.enqueue(claim.routine, claim.scheduled_at, claim.late_seconds, False)
        elif decision == "run_late":
            self._runner.enqueue(claim.routine, claim.scheduled_at, claim.late_seconds, True)
        elif decision == "missed_notice":
            self._runner.enqueue_missed_notice(claim.routine, claim.scheduled_at)
        # "skip": recorded as skipped by the claim, nothing is sent

    # ------------------------------------------------------ pause and resume

    def pause(self, routine_id: int, now: datetime | None = None) -> Routine | None:
        """next_run_at becomes NULL, so the routine is never due (14.1)."""
        return self._repo.pause_routine(routine_id, now or self._clock.now())

    def resume(self, routine_id: int, now: datetime | None = None) -> Routine | None:
        """next_run_at = next occurrence after now; an elapsed once routine
        stays paused and the unchanged routine is returned (14.2, 14.3)."""
        return self._repo.resume_routine(routine_id, now or self._clock.now())

    # ------------------------------------------------------------ session sweep

    async def sweep_sessions(self, now: datetime | None = None) -> None:
        async with self._lock:
            await self._sweep_sessions(now or self._clock.now())

    async def _sweep_sessions(self, now: datetime) -> None:
        """Expire an idle Ask_Session once, remove its keyboard, send one
        silent line (25.3-25.5)."""
        try:
            expired = self._store.expire_ask_session(now, self._idle)
        except Exception as exc:
            log.error("session sweep failed type=%s", type(exc).__name__)
            return
        if expired is None:
            return
        if expired.last_message_id is not None:
            try:
                await self._bot.edit_message_reply_markup(
                    chat_id=self._chat_id,
                    message_id=expired.last_message_id,
                    reply_markup=None,
                )
            except Exception as exc:
                # "message is not modified" and "message to edit not found"
                # are expected; anything else is logged by type only.
                log.info("keyboard removal skipped type=%s", type(exc).__name__)
        try:
            await self._bot.send_message(
                chat_id=self._chat_id,
                text=texts.SESSION_EXPIRED_SILENT,
                disable_notification=True,
            )
        except Exception as exc:
            log.warning("session expiry notice failed type=%s", type(exc).__name__)

    # ------------------------------------------------------------- housekeeping

    def _housekeeping(self, now: datetime) -> None:
        try:
            self._repo.purge_housekeeping(now)
            self._store.purge_ask_data(now, self._idle)
        except Exception as exc:
            log.error("housekeeping failed type=%s", type(exc).__name__)
        try:
            purge_prompts(self._store, now)
        except Exception as exc:
            log.error("prompt purge failed type=%s", type(exc).__name__)
        try:
            agent_context.purge(self._store, now)
            agent_pending.purge(self._store, now)
        except Exception as exc:
            log.error("agent purge failed type=%s", type(exc).__name__)
