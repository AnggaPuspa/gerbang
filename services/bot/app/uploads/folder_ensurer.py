"""Create the semester course folders in Drive through the Drive MCP ``create_folder`` tool.

Best effort and idempotent: ``create_folder`` answers ``created`` or ``exists``, nothing is
ever moved, overwritten or deleted. Paths that were ensured recently are remembered in
memory (and forgotten on any error), so a sync that changes nothing makes no calls. When
the MCP server is unreachable or write mode is off, nothing raises: the folders are then
created at the first upload (the upload endpoint creates missing parent folders).
Only counts are logged, never names or paths.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from app.lms.course_plan import BANK, PlannedCourse

log = logging.getLogger(__name__)

TOOL = "create_folder"
CALL_TIMEOUT = 15.0
TOTAL_TIMEOUT = 60.0
CACHE_TTL = 6 * 3600.0
MAX_FOLDERS = 100
STOP_AFTER_FAILURES = 2  # consecutive failures, then the rest of the run is skipped
_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")


@dataclass(frozen=True)
class EnsureReport:
    created: int = 0
    existed: int = 0
    failed: int = 0
    disabled: bool = False

    @property
    def text(self) -> str:
        return f"Folder Drive: {self.created} dibuat, {self.existed} sudah ada, {self.failed} gagal"


def safe_course_path(path: str) -> bool:
    """True for ``courses/<semester>[/<slug>]`` made of plain kebab-case segments."""
    parts = path.split("/")
    return (
        2 <= len(parts) <= 3 and parts[0] == BANK
        and all(_SEGMENT.match(p) for p in parts[1:])
    )


class DriveFolderEnsurer:
    def __init__(
        self,
        client_getter: Callable[[], Any],
        *,
        enabled: bool = True,
        call_timeout: float = CALL_TIMEOUT,
        total_timeout: float = TOTAL_TIMEOUT,
        ttl: float = CACHE_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client_getter = client_getter
        self._enabled = enabled
        self._call_timeout = call_timeout
        self._total_timeout = total_timeout
        self._ttl = ttl
        self._clock = clock
        self._ensured: dict[str, float] = {}
        self._lock = asyncio.Lock()

    def _fresh(self, path: str) -> bool:
        at = self._ensured.get(path)
        return at is not None and self._clock() - at < self._ttl

    async def _create(self, client: Any, path: str) -> str:
        """'created' | 'exists' | '' on any failure (the path is then forgotten)."""
        try:
            result = await asyncio.wait_for(
                client.call_tool(TOOL, {"path": path}, retry_on_network=True), self._call_timeout
            )
            status = json.loads(result.text).get("status") if not result.is_error else ""
        except Exception:  # noqa: BLE001 - never fail a sync because of Drive
            status = ""
        if status in ("created", "exists"):
            self._ensured[path] = self._clock()
            return status
        self._ensured.pop(path, None)
        return ""

    async def ensure(self, plans: Iterable[PlannedCourse]) -> EnsureReport:
        """Ensure the semester folder and every course folder. Never raises."""
        if not self._enabled:
            return EnsureReport(disabled=True)
        client = self._client_getter()
        paths = sorted({p.path for p in plans})[:MAX_FOLDERS]
        paths = [p for p in paths if safe_course_path(p)]
        if client is None:
            return EnsureReport(disabled=True)  # no MCP client: folders appear at first upload
        async with self._lock:
            try:
                report = await asyncio.wait_for(self._run(client, paths), self._total_timeout)
            except Exception as exc:  # noqa: BLE001 - includes the total timeout
                log.warning("course folders ensure aborted: %s", type(exc).__name__)
                report = EnsureReport(failed=len(paths))
        log.info(
            "course folders ensured: created=%d existed=%d failed=%d",
            report.created, report.existed, report.failed,
        )
        return report

    async def _run(self, client: Any, paths: list[str]) -> EnsureReport:
        created = existed = failed = streak = 0
        done_semesters: set[str] = set()
        for i, path in enumerate(paths):
            if streak >= STOP_AFTER_FAILURES:
                failed += len(paths) - i
                break
            semester = "/".join(path.split("/")[:2])
            if semester not in done_semesters and not self._fresh(semester):
                if not await self._create(client, semester):
                    failed += 1
                    streak += 1
                    continue
            done_semesters.add(semester)
            if self._fresh(path):
                existed += 1
                streak = 0
                continue
            status = await self._create(client, path)
            if status == "created":
                created += 1
                streak = 0
            elif status == "exists":
                existed += 1
                streak = 0
            else:
                failed += 1
                streak += 1
        return EnsureReport(created, existed, failed)
