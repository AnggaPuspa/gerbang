"""Routine runner: one worker drains a queue and runs routines one at a time.

Requirements 15.1-15.5, 19.8-19.16, 19.23, 19.24.

The runner never writes notes, never writes to Hindsight and never opens or
changes an Ask_Session. A manual run never touches routine state or the run
log. It implements ``RunnerPort`` of ``app.routines.engine``.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

from app import texts
from app.ai.openrouter import AIUnavailable
from app.capture.cleaning import limit_lines
from app.clock import Clock
from app.memory.ask import (
    _discover_available,
    _facts_block,
    _source_banks,
    no_results_notice,
    retrieve_banks,
)
from app.memory.hindsight import BankNotAllowed
from app.monitor.brief import build_morning_brief
from app.routines.model import Routine
from app.routines.repo import RoutineRepo
from app.store import Store
from app.study.refresher import send_scheduled_refresher
from app.telegram_format import (
    escape_html,
    prepare_html_chunks,
    render_ask_html,
    send_html_reply,
    split_telegram_html,
)

log = logging.getLogger(__name__)

MANUAL_SUFFIX = " · manual"
LATE_SUFFIX = " (terlambat)"
MAX_BODY_LINES = 12
TELEGRAM_LIMIT = 4096

# Retry policy (19.15): up to 3 retries, at most 300 seconds of waiting.
RETRY_WAITS = (15.0, 60.0, 180.0)
RETRY_AFTER_CAP = 60.0
RETRY_BUDGET_SECONDS = 300.0

_STUDY_REASONS = {
    "no_material": "STUDY_NO_MATERIAL",
    "hindsight_error": "STUDY_HINDSIGHT_DOWN",
    "ai_unavailable": "STUDY_AI_UNAVAILABLE",
}

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class _Job:
    routine: Routine
    scheduled_at: datetime | None
    late_marked: bool = False
    manual: bool = False
    missed: bool = False


class _RunFailed(Exception):
    """A provider failure that was already reported to the user."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class _RetryingBot:
    """Bot facade whose ``send_message`` retries temporary Telegram errors."""

    def __init__(self, runner: "RoutineRunner") -> None:
        self._runner = runner

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        return await self._runner._send(text, **kwargs)


class RoutineRunner:
    def __init__(
        self,
        repo: RoutineRepo,
        store: Store,
        reader,
        router,
        settings,
        bot,
        chat_id: int,
        clock: Clock,
        sleep: Sleep | None = None,
    ) -> None:
        self._repo = repo
        self._store = store
        self._reader = reader
        self._router = router
        self._settings = settings
        self._bot = bot
        self._chat_id = chat_id
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._queue: asyncio.Queue[_Job] = asyncio.Queue()
        self._pending: dict[int, int] = {}  # routine id -> queued or running jobs
        self._task: asyncio.Task | None = None
        self.lms_sync = None  # set by app.main when LMS is enabled
        self.agent_runner = None  # AgentRunner, set by app.main when the Agent is on
        self.bot_data: dict | None = None  # application bot_data for agent tools

    # ------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._worker())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def drain(self) -> None:
        """Wait until the queue is empty and the current job is done."""
        await self._queue.join()

    # ---------------------------------------------------------------- intake

    def enqueue(
        self, routine: Routine, scheduled_at: datetime, late_seconds: int, late_marked: bool
    ) -> None:
        self._put(_Job(routine, scheduled_at, late_marked=late_marked))

    def enqueue_missed_notice(self, routine: Routine, scheduled_at: datetime) -> None:
        self._put(_Job(routine, scheduled_at, missed=True))

    def request_manual(self, routine: Routine) -> bool:
        """Queue a Manual_Run. False means a run of it is already queued or in
        progress, so the caller answers "sedang berjalan" (15.5)."""
        if self._pending.get(routine.id, 0) > 0:
            return False
        self._put(_Job(routine, None, manual=True))
        return True

    def is_running(self, routine_id: int) -> bool:
        return self._pending.get(routine_id, 0) > 0

    def _put(self, job: _Job) -> None:
        self._pending[job.routine.id] = self._pending.get(job.routine.id, 0) + 1
        self._queue.put_nowait(job)

    # ---------------------------------------------------------------- worker

    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._process(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # one failure never stops the worker (19.8)
                log.error("routine job crashed type=%s", type(exc).__name__)
            finally:
                left = self._pending.get(job.routine.id, 1) - 1
                if left > 0:
                    self._pending[job.routine.id] = left
                else:
                    self._pending.pop(job.routine.id, None)
                self._queue.task_done()

    async def _process(self, job: _Job) -> None:
        routine = job.routine
        if job.missed:
            await self._run_missed(job)
            return
        state, detail = "sent", None
        try:
            detail = await self._run_kind(job)
        except _RunFailed as exc:
            state, detail = "failed", exc.detail
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state, detail = "failed", type(exc).__name__
            log.error("routine %s failed type=%s", routine.id, type(exc).__name__)
            if not isinstance(exc, (BadRequest, Forbidden, NetworkError, RetryAfter)):
                await self._notify_failure(routine)
        if job.manual or job.scheduled_at is None:
            return  # a Manual_Run never changes state or the run log (15.2)
        try:
            self._repo.finish_run(
                routine.id, job.scheduled_at, state, self._clock.now(), detail
            )
        except Exception as exc:
            log.error("finish_run failed type=%s", type(exc).__name__)

    async def _run_missed(self, job: _Job) -> None:
        routine, state, detail = job.routine, "missed", None
        try:
            await self._send(
                texts.ROUTINE_MISSED_NOTICE.format(name=routine.name),
            )
        except Exception as exc:
            state, detail = "failed", type(exc).__name__
        if job.scheduled_at is not None:
            try:
                self._repo.finish_run(
                    routine.id, job.scheduled_at, state, self._clock.now(), detail
                )
            except Exception as exc:
                log.error("finish_run failed type=%s", type(exc).__name__)

    # ----------------------------------------------------------------- kinds

    @staticmethod
    def _suffix(job: _Job) -> str:
        if job.manual:
            return MANUAL_SUFFIX
        return LATE_SUFFIX if job.late_marked else ""

    async def _run_kind(self, job: _Job) -> str | None:
        kind = job.routine.kind
        if kind == "reminder":
            await self._run_reminder(job)
        elif kind == "memory":
            await self._run_memory(job)
        elif kind == "study":
            await self._run_study(job)
        elif kind == "brief":
            await self._run_brief(job)
        elif kind == "lms":
            await self._run_lms(job)
        elif kind == "agent":
            return await self._run_agent(job)
        else:
            raise _RunFailed("kind")
        return None

    def _header(self, job: _Job) -> str:
        return f"<b>{escape_html(job.routine.name)}</b>{escape_html(self._suffix(job))}"

    async def _run_reminder(self, job: _Job) -> None:
        body = escape_html(job.routine.purpose)
        await self._send_html(f"{self._header(job)}\n{body}")

    async def _run_memory(self, job: _Job) -> None:
        routine = job.routine
        scope = routine.scope
        if scope.kind == "all":
            candidates = list(await _discover_available(self._reader))
        else:
            candidates = list(scope.banks)
        banks: list[str] = []
        for bank in dict.fromkeys(candidates):
            try:
                self._reader.assert_bank_allowed(bank)
            except BankNotAllowed:
                continue
            banks.append(bank)

        retrieval = None
        if banks:
            retrieval = await retrieve_banks(routine.purpose, self._reader, banks)
        if retrieval is None or retrieval.status in ("no_results", "bank_not_allowed"):
            notice = escape_html(no_results_notice(banks))
            await self._send_html(f"{self._header(job)}\n{notice}")
            return
        if retrieval.status != "ok":  # hindsight_down
            await self._notify_failure(routine)
            raise _RunFailed("hindsight")

        messages = [
            {"role": "system", "content": texts.ROUTINE_MEMORY_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": texts.ROUTINE_MEMORY_USER.format(
                    purpose=routine.purpose, facts=_facts_block(retrieval.facts)
                ),
            },
        ]
        try:
            result = await self._router.chat(messages)
        except AIUnavailable:
            await self._notify_failure(routine)
            raise _RunFailed("router")
        answer = limit_lines((result.text or "").strip(), MAX_BODY_LINES)
        if not answer.strip():
            await self._notify_failure(routine)
            raise _RunFailed("router")
        body = render_ask_html(answer, _source_banks(retrieval.facts))
        await self._send_html(f"{self._header(job)}\n\n{body}")

    async def _run_study(self, job: _Job) -> None:
        routine = job.routine
        status = await send_scheduled_refresher(
            _RetryingBot(self),
            self._chat_id,
            self._store,
            self._reader,
            self._router,
            header_suffix=self._suffix(job),
        )
        if status == "sent":
            return
        if status in _STUDY_REASONS:
            await self._send(
                texts.ROUTINE_STUDY_NOTICE.format(
                    name=routine.name, reason=getattr(texts, _STUDY_REASONS[status])
                )
            )
            if status == "no_material":
                return  # the notice is the result
            raise _RunFailed(status)
        raise _RunFailed("error")  # includes Telegram errors swallowed by the refresher

    async def _run_brief(self, job: _Job) -> None:
        try:
            text = await build_morning_brief(
                settings=self._settings,
                store=self._store,
                now=self._clock.now(),
                header_suffix=self._suffix(job),
            )
        except Exception as exc:
            log.error("brief failed type=%s", type(exc).__name__)
            await self._notify_failure(job.routine)
            raise _RunFailed("brief")
        await self._send(text[:TELEGRAM_LIMIT])

    async def _run_lms(self, job: _Job) -> None:
        """Daily digest: today's schedule and pending tasks from lms.db (no LLM)."""
        from app.lms.views import build_digest

        sync = self.lms_sync
        if sync is None:
            await self._send(f"{job.routine.name}{self._suffix(job)}\n{texts.LMS_DISABLED}")
            return
        try:
            body = build_digest(sync.store, self._clock.now())
        except Exception as exc:
            log.error("lms digest failed type=%s", type(exc).__name__)
            await self._notify_failure(job.routine)
            raise _RunFailed("lms")
        await self._send(f"{job.routine.name}{self._suffix(job)}\n{body}"[:TELEGRAM_LIMIT])

    async def _run_agent(self, job: _Job) -> str | None:
        """Run the routine prompt through the Agent (routine mode, no chat context).

        Returns the run detail: ``"quiet"`` when nothing is sent. Nothing the
        model or the tools return is logged.
        """
        from app.agent import copy as agent_copy
        from app.agent.prompts import is_quiet_reply
        from app.agent.runner import AgentRequest
        from app.agent.tools import ToolContext

        routine = job.routine
        bot_data = self.bot_data if self.bot_data is not None else {}
        agent = self.agent_runner or bot_data.get("agent")
        if agent is None:
            await self._notify_failure(routine)
            raise _RunFailed("agent")
        timeout = getattr(self._settings, "agent_routine_timeout_seconds", 120) + 15
        req = AgentRequest(text=routine.purpose, mode="routine", on_status=None)
        ctx = ToolContext(
            bot_data=bot_data,
            bot=self._bot,
            chat_id=self._chat_id,
            now=self._clock.now(),
            mode="routine",
        )
        try:
            result = await asyncio.wait_for(agent.run(req, ctx), timeout)
        except Exception as exc:  # AgentUnavailable, AgentTimeout, anything else
            log.error("agent routine %s failed type=%s", routine.id, type(exc).__name__)
            await self._notify_failure(routine)
            raise _RunFailed(type(exc).__name__)
        answer = (result.text or "") if result is not None else ""
        header = self._header(job)
        if is_quiet_reply(answer):
            if job.manual:
                await self._send_html(
                    f"{header}\n{escape_html(agent_copy.QUIET_NOTICE)}"
                )
            return "quiet"
        chunks = prepare_html_chunks(
            answer.strip(), html_limit=TELEGRAM_LIMIT - len(header) - 2
        )
        chunks[0] = f"{header}\n\n{chunks[0]}"
        for chunk in chunks:
            await self._send_html(chunk)
        return None
    # --------------------------------------------------------------- sending

    async def _notify_failure(self, routine: Routine) -> None:
        """One short notice with the routine name and no raw error (19.14)."""
        try:
            await self._send(texts.ROUTINE_RUN_FAILED_NAMED.format(name=routine.name))
        except Exception as exc:
            log.warning("failure notice not sent type=%s", type(exc).__name__)

    async def _send_html(self, html: str) -> None:
        chunks = [html] if len(html) <= TELEGRAM_LIMIT else split_telegram_html(html)
        for chunk in chunks:
            if chunk:
                await send_html_reply(self._send, chunk)

    async def _send(self, text: str, **kwargs: Any) -> Any:
        """send_message with retries on RetryAfter, TimedOut and NetworkError.

        At most 3 retries and 300 seconds of waiting. BadRequest and Forbidden
        fail at once (19.15).
        """
        attempt, waited = 0, 0.0
        while True:
            try:
                return await self._bot.send_message(
                    chat_id=self._chat_id, text=text, **kwargs
                )
            except (BadRequest, Forbidden):
                raise  # BadRequest is a NetworkError subclass: check it first
            except (RetryAfter, TimedOut, NetworkError) as exc:
                if attempt >= len(RETRY_WAITS):
                    raise
                if isinstance(exc, RetryAfter):
                    raw = exc.retry_after
                    seconds = raw.total_seconds() if hasattr(raw, "total_seconds") else raw
                    wait = min(float(seconds), RETRY_AFTER_CAP)
                else:
                    wait = RETRY_WAITS[attempt]
                if waited + wait > RETRY_BUDGET_SECONDS:
                    raise
                log.info("telegram send retry %d type=%s", attempt + 1, type(exc).__name__)
                await self._sleep(wait)
                waited += wait
                attempt += 1
