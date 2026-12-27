"""Sync orchestration: Moodle -> lms.db -> notifications.

Token errors pause syncing (one Telegram warning) until the token changes.
Other errors are recorded in ``sync_state`` and retried on the next run.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from app import texts
from app.clock import Clock
from app.lms.client import (
    LmsApiError,
    LmsError,
    LmsNetworkError,
    LmsTokenError,
    MoodleClient,
)
from app.lms.config import LmsConfig
from app.lms.format import LOCAL_TZ
from app.lms.course_plan import plan_courses
from app.lms.materials import sync_materials
from app.lms.models import Course
from app.lms.notify import Send, notify_due
from app.lms.parse import (
    enrich_courses,
    parse_action_events,
    parse_course_details,
    parse_courses,
    parse_site_info,
)
from app.lms.schedule_source import ScheduleSource
from app.lms.store import LmsStore

logger = logging.getLogger(__name__)

MAX_EVENT_PAGES = 5
EVENT_PAGE_SIZE = 50
LEDGER_RETENTION_SECONDS = 30 * 86400

STATUS_OK = "ok"
STATUS_DISABLED = "disabled"
STATUS_PAUSED = "paused"
STATUS_TOKEN_ERROR = "token_error"
STATUS_NETWORK_ERROR = "network_error"
STATUS_API_ERROR = "api_error"
STATUS_SKIPPED = "skipped"

KEEPALIVE_ALERT_AFTER = 3  # consecutive transient failures before a Telegram alert

Listener = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class SyncResult:
    status: str
    courses: int = 0
    assignments: int = 0
    schedule: int = 0
    sent: int = 0
    folders: str = ""  # "Folder Drive: N dibuat, M sudah ada, K gagal" or ""


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def start_of_today_ts(now: datetime) -> int:
    local = now.astimezone(LOCAL_TZ)
    return int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


class LmsSync:
    def __init__(
        self,
        config: LmsConfig,
        store: LmsStore,
        client: MoodleClient | None,
        schedule_source: ScheduleSource,
        send: Send,
        clock: Clock,
    ) -> None:
        self._config = config
        self._store = store
        self._client = client
        self._schedule_source = schedule_source
        self._send = send
        self._clock = clock
        self._lock = asyncio.Lock()
        self.courses: list[Course] = []
        self.listeners: list[Listener] = []
        # Drive folder ensurer (app/uploads/folder_ensurer.py); wired in main, optional.
        self.folder_ensurer: Any = None

    @property
    def store(self) -> LmsStore:
        return self._store

    @property
    def client(self) -> MoodleClient | None:
        return self._client

    @property
    def config(self) -> LmsConfig:
        return self._config

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._store.close()

    async def run_once(self) -> SyncResult:
        """Run one sync. Never raises."""
        if not self._config.enabled or self._client is None:
            return SyncResult(STATUS_DISABLED)
        fp = token_fingerprint(self._config.token)
        if self._store.get_state("paused_token_fp") == fp:
            return SyncResult(STATUS_PAUSED)
        async with self._lock:
            now = self._clock.now()
            try:
                result = await self._sync(now)
            except LmsTokenError as exc:
                return await self._on_token_error(exc, fp, now)
            except LmsNetworkError:
                return self._record(STATUS_NETWORK_ERROR, now)
            except LmsError as exc:
                logger.warning("lms sync failed: %s", type(exc).__name__)
                return self._record(STATUS_API_ERROR, now)
            except Exception as exc:  # noqa: BLE001 - scheduler job must not crash
                logger.error("lms sync crashed: %s", type(exc).__name__)
                return self._record(STATUS_API_ERROR, now)
        self._record(STATUS_OK, now)
        result = replace(result, folders=await self._ensure_folders(now))
        for listener in self.listeners:
            try:
                await listener()
            except Exception as exc:  # noqa: BLE001
                logger.error("lms sync listener failed: %s", type(exc).__name__)
        return result

    async def _ensure_folders(self, now: datetime) -> str:
        """Create the Drive folders of the active courses; returns the report line or ''.

        Best effort, never raises: folders are also created lazily at the first upload.
        """
        if self.folder_ensurer is None:
            return ""
        try:
            report = await self.folder_ensurer.ensure(plan_courses(self.courses, now))
        except Exception as exc:  # noqa: BLE001
            logger.warning("lms folder ensure failed: %s", type(exc).__name__)
            return ""
        return "" if getattr(report, "disabled", True) else str(report.text)

    async def keepalive(self, cooldown_minutes: int = 360) -> SyncResult:
        """Make one cheap read-only call so an idle token stays active. Never raises.

        Skipped when a sync succeeded within the keepalive window (it already
        counts as activity) or when syncing is paused for this same token.
        Quiet hours do not apply: nothing is sent on success.
        """
        cfg = self._config
        if not cfg.keepalive_active or self._client is None:
            return SyncResult(STATUS_DISABLED)
        fp = token_fingerprint(cfg.token)
        if self._store.get_state("paused_token_fp") == fp:
            return SyncResult(STATUS_PAUSED)
        async with self._lock:
            now = self._clock.now()
            now_ts = int(now.timestamp())
            last_ok = self._store.get_state("last_ok_ts")
            if last_ok and last_ok.isdigit() and 0 <= now_ts - int(last_ok) < (
                cfg.keepalive_interval_hours * 3600
            ):
                logger.info("lms keepalive skipped: recent sync")
                return SyncResult(STATUS_SKIPPED)
            try:
                await self._client.site_info()
            except LmsTokenError as exc:
                logger.error("lms token rejected by keepalive (%s); sync paused", exc.code)
                self._record_keepalive("token_error", now_ts)
                self._record(STATUS_TOKEN_ERROR, now)
                try:
                    await self._send(texts.LMS_KEEPALIVE_TOKEN_ALERT.format(code=exc.code))
                except Exception as send_exc:  # noqa: BLE001 - retried next run
                    logger.warning("lms token alert failed: %s", type(send_exc).__name__)
                    return SyncResult(STATUS_TOKEN_ERROR)
                self._store.set_state("paused_token_fp", fp)
                return SyncResult(STATUS_TOKEN_ERROR)
            except LmsNetworkError:
                return await self._keepalive_failed(STATUS_NETWORK_ERROR, now_ts, cooldown_minutes)
            except Exception as exc:  # noqa: BLE001 - scheduler job must not crash
                logger.warning("lms keepalive failed: %s", type(exc).__name__)
                return await self._keepalive_failed(STATUS_API_ERROR, now_ts, cooldown_minutes)
            self._store.set_state("keepalive_failures", "0")
            self._record_keepalive(STATUS_OK, now_ts)
            logger.info("lms keepalive ok")
            return SyncResult(STATUS_OK)

    def _record_keepalive(self, status: str, now_ts: int) -> None:
        self._store.set_state("keepalive_ts", str(now_ts))
        self._store.set_state("keepalive_status", status)

    async def _keepalive_failed(self, status: str, now_ts: int, cooldown_minutes: int) -> SyncResult:
        self._record_keepalive(status, now_ts)
        raw = self._store.get_state("keepalive_failures") or "0"
        failures = (int(raw) if raw.isdigit() else 0) + 1
        self._store.set_state("keepalive_failures", str(failures))
        logger.warning("lms keepalive failed: %s (%d in a row)", status, failures)
        if failures < KEEPALIVE_ALERT_AFTER:
            return SyncResult(status)
        last = self._store.get_state("keepalive_alert_ts")
        if last and last.isdigit() and now_ts - int(last) < max(0, cooldown_minutes) * 60:
            return SyncResult(status)
        try:
            await self._send(texts.LMS_KEEPALIVE_FAILING.format(count=failures, reason=status))
            self._store.set_state("keepalive_alert_ts", str(now_ts))
        except Exception as exc:  # noqa: BLE001 - retried next run
            logger.warning("lms keepalive alert failed: %s", type(exc).__name__)
        return SyncResult(status)

    async def _sync(self, now: datetime) -> SyncResult:
        assert self._client is not None
        now_ts = int(now.astimezone(timezone.utc).timestamp())
        info = parse_site_info(await self._client.site_info())
        if info.user_id <= 0:
            raise LmsApiError("nouserid")
        courses = parse_courses(await self._client.users_courses(info.user_id), now_ts)
        courses = await self._add_course_details(courses)
        events = await self._fetch_events(start_of_today_ts(now))
        assignments = parse_action_events(events)
        schedule = self._schedule_source.entries(courses)

        self._store.replace_courses(courses)
        self._store.replace_assignments(assignments)
        self._store.replace_schedule(schedule)
        self.courses = courses

        baseline = self._store.get_state("baseline_done") is None
        sent = await notify_due(
            self._store,
            assignments,
            self._send,
            now_ts=now_ts,
            stages=self._config.reminder_stages_hours,
            quiet_start=self._config.quiet_start,
            quiet_end=self._config.quiet_end,
            baseline=baseline,
        )
        if baseline:
            self._store.set_state("baseline_done", "1")
        self._store.prune_ledger(now_ts - LEDGER_RETENTION_SECONDS)
        try:
            mats = await sync_materials(self._client, self._store, courses, self._config, now_ts)
            self._store.set_state("materi_tracked", str(mats.tracked))
        except LmsTokenError:
            raise
        except Exception as exc:  # noqa: BLE001 - materials never fail the main sync
            logger.warning("lms materials sync failed: %s", type(exc).__name__)
        return SyncResult(STATUS_OK, len(courses), len(assignments), len(schedule), sent)

    async def _add_course_details(self, courses: list[Course]) -> list[Course]:
        """Add custom fields (jadwal_kelas) and lecturers. Never fails the sync."""
        assert self._client is not None
        try:
            payload = await self._client.courses_by_ids([c.id for c in courses])
        except LmsTokenError:
            raise
        except LmsError as exc:
            logger.warning("lms course details skipped: %s", type(exc).__name__)
            return courses
        return enrich_courses(courses, parse_course_details(payload))

    async def _fetch_events(self, timesortfrom: int) -> list[dict]:
        assert self._client is not None
        events: list[dict] = []
        after: int | None = None
        for _ in range(MAX_EVENT_PAGES):
            page = await self._client.action_events(
                timesortfrom, limitnum=EVENT_PAGE_SIZE, aftereventid=after
            )
            batch = [e for e in page.get("events") or [] if isinstance(e, dict)]
            events.extend(batch)
            last = page.get("lastid")
            if len(batch) < EVENT_PAGE_SIZE or not last:
                break
            after = int(last)
        return events

    def _record(self, status: str, now: datetime) -> SyncResult:
        ts = str(int(now.timestamp()))
        self._store.set_state("last_sync_ts", ts)
        self._store.set_state("last_status", status)
        if status == STATUS_OK:
            self._store.set_state("last_ok_ts", ts)
        return SyncResult(status)

    async def _on_token_error(self, exc: LmsTokenError, fp: str, now: datetime) -> SyncResult:
        logger.error("lms token rejected (%s); sync paused", exc.code)
        self._record(STATUS_TOKEN_ERROR, now)
        try:
            await self._send(texts.LMS_TOKEN_ALERT.format(code=exc.code))
        except Exception as send_exc:  # noqa: BLE001 - retried next run
            logger.warning("lms token alert failed: %s", type(send_exc).__name__)
            return SyncResult(STATUS_TOKEN_ERROR)
        self._store.set_state("paused_token_fp", fp)
        return SyncResult(STATUS_TOKEN_ERROR)
