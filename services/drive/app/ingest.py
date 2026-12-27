"""Auto-ingest: Drive files -> Hindsight memory banks.

Flow for one file:
    watchdog event / periodic scan / trigger_ingest
      -> row 'pending' with not_before = now + debounce
      -> worker (serial, one file at a time) once not_before has passed:
           size/mtime changed since queued?  -> wait another debounce (not stable yet)
           SHA-256 equals what Hindsight has? -> mark synced, no API call
           extract text -> POST /memories (async) -> mark synced
    file gone from its recorded path (deleted, moved or renamed)
      -> row 'deleting' after debounce -> DELETE /documents/{id} -> row removed
    file still at its recorded path but no longer an ingest target (mapping or
    INGEST_EXCLUDE_PATHS changed): never deleted from Hindsight and never re-queued; the
    old document stays until it is cleaned up separately.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import stat
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.config import Settings
from app.extract import ExtractionError, extract_full_text, sha256_file
from app.hindsight import HindsightClient, HindsightError
from app.mapping import BankMapper
from app.paths import Drive, DrivePathError, is_under, is_visible_rel, iso_time
from app.state import FileRow, StateStore

log = logging.getLogger("bridge.ingest")

# Hindsight rejects these outright; retrying the same content will not help.
PERMANENT_STATUSES = frozenset({400, 413, 422})
API_OUTCOMES = frozenset({"retained", "deleted", "retain_failed", "delete_failed"})
IDLE_ERROR_PAUSE = 5.0


class IngestService:
    def __init__(
        self,
        settings: Settings,
        drive: Drive,
        store: StateStore,
        mapper: BankMapper,
        client: HindsightClient | None = None,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.drive = drive
        self.store = store
        self.mapper = mapper
        self.client = client
        self.clock = clock
        self._sleep = sleep
        self.worker_running = False
        self.watcher_running = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._observer: Any = None

    @property
    def active(self) -> bool:
        return self.client is not None and self.settings.ingest_active

    @property
    def _debounce(self) -> float:
        return self.settings.debounce_seconds

    def _notify(self) -> None:
        """Wake the worker. Safe to call from any thread."""
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None and not loop.is_closed():
            loop.call_soon_threadsafe(wake.set)

    # -- queueing (thread-safe; called from MCP tools, the watcher and the scan) ----

    def _eligible_stat(self, rel: str) -> os.stat_result | None:
        """stat() of a regular, visible file inside the drive, or None."""
        try:
            _, real = self.drive.resolve(rel)
            st = real.stat()
        except (DrivePathError, OSError):
            return None
        return st if stat.S_ISREG(st.st_mode) else None

    def enqueue_file(self, rel: str, *, force: bool = False) -> bool:
        """Queue one file if it is an ingest target. Returns True when it was queued.

        Without ``force``, a file whose size and mtime match the stored row is skipped.
        """
        target = self.mapper.target_for(rel)
        if target is None:
            return False
        st = self._eligible_stat(rel)
        if st is None:
            return False
        row = self.store.get(rel)
        if (
            not force
            and row is not None
            and row.status != "deleting"
            and (row.size, row.mtime_ns) == (st.st_size, st.st_mtime_ns)
        ):
            return False
        self.store.enqueue(
            rel,
            target.bank_id,
            target.document_id,
            st.st_size,
            st.st_mtime_ns,
            self.clock(),
            self._debounce,
        )
        self._notify()
        return True

    def handle_changed(self, rel: str, is_dir: bool) -> int:
        """A file or folder appeared or changed. Returns the number of files queued."""
        if not is_visible_rel(rel):
            return 0
        if not is_dir:
            return int(self.enqueue_file(rel))
        if not self.mapper.could_contain_targets(rel):
            return 0
        queued = 0
        for start in self.walk_starts(rel):
            for entry in self._walk_eligible(start):
                queued += self.enqueue_file(entry.rel)
        return queued

    def handle_removed(self, rel: str) -> int:
        """A file or folder disappeared. Schedules delete sync for rows that are really gone."""
        if not is_visible_rel(rel):
            return 0
        now = self.clock()
        removed = 0
        for row in self.store.rows_under(rel):
            if row.status == "deleting":
                continue
            if self._eligible_stat(row.rel_path):
                continue  # still there (atomic save, or now excluded by the rules: keep)
            self.store.mark_deleting(row.rel_path, now, self._debounce)
            removed += 1
        if removed:
            self._notify()
        return removed

    def walk_starts(self, rel: str) -> list[str]:
        """Folders to walk so that every ingest target under ``rel`` is visited once."""
        roots = self.mapper.ingest_roots()
        if any(is_under(rel, root) for root in roots):
            return [rel]
        return [root for root in roots if is_under(root, rel)]

    def _walk_eligible(self, start: str):
        try:
            rel, real = self.drive.resolve(start)
        except DrivePathError:
            return
        if not real.is_dir():
            return
        if not self.mapper.could_contain_targets(rel):
            return
        for entry in self.drive.walk_files(rel, real, self.mapper.could_contain_targets):
            if self.mapper.target_for(entry.rel) is not None:
                yield entry

    def trigger(self, user_path: str) -> dict[str, Any]:
        """Re-queue every ingest target at or below ``user_path``."""
        rel, real = self.drive.resolve(user_path)
        queued = skipped = 0
        if real.is_file():
            if self.enqueue_file(rel, force=True):
                queued = 1
            else:
                skipped = 1
        else:
            for start in self.walk_starts(rel):
                for entry in self._walk_eligible(start):
                    if self.enqueue_file(entry.rel, force=True):
                        queued += 1
                    else:
                        skipped += 1
        result: dict[str, Any] = {
            "path": rel or "/",
            "queued": queued,
            "not_eligible": skipped,
            "ingest_active": self.active,
            "debounce_seconds": self._debounce,
        }
        if queued == 0:
            result["note"] = (
                "Nothing under this path is an ingest target. Only .md/.txt/.pdf/.docx files in "
                "notes/, courses/_lms/ and projects/<allowlisted bank>/ are ingested, "
                "minus anything under INGEST_EXCLUDE_PATHS."
            )
            if self.mapper.is_excluded(rel):
                result["note"] += " This path is excluded by INGEST_EXCLUDE_PATHS."
        elif not self.active:
            result["note"] = (
                "Files are queued, but auto-ingest is inactive (no Hindsight URL/API key or "
                "INGEST_ENABLED=false). They will be processed once it is enabled."
            )
        else:
            result["note"] = "Unchanged files (same SHA-256) are skipped without calling Hindsight."
        return result

    def scan(self) -> dict[str, Any]:
        """Reconcile the state table with the drive. Safe to run at any time."""
        now = self.clock()
        if not self.drive.looks_mounted():
            log.warning(
                "Drive root %s is missing or empty; scan skipped so nothing gets deleted",
                self.drive.root,
            )
            return {"skipped": True, "queued": 0, "removed": 0}
        rows = self.store.all_rows()
        seen: set[str] = set()
        queued = removed = 0
        for start in self.mapper.ingest_roots():
            for entry in self._walk_eligible(start):
                seen.add(entry.rel)
                row = rows.get(entry.rel)
                if (
                    row is not None
                    and row.status != "deleting"
                    and (row.size, row.mtime_ns) == (entry.size, entry.mtime_ns)
                ):
                    continue
                target = self.mapper.target_for(entry.rel)
                assert target is not None
                self.store.enqueue(
                    entry.rel,
                    target.bank_id,
                    target.document_id,
                    entry.size,
                    entry.mtime_ns,
                    now,
                    self._debounce,
                )
                queued += 1
        for rel, row in rows.items():
            if rel not in seen and row.status != "deleting":
                if self._eligible_stat(rel):
                    continue  # still on disk but no longer an ingest target: keep the document
                self.store.mark_deleting(rel, now, self._debounce)
                removed += 1
        self.store.set_meta("last_scan_at", iso_time(now))
        if queued or removed:
            log.info("Scan: %d file(s) queued, %d file(s) gone", queued, removed)
            self._notify()
        return {"skipped": False, "queued": queued, "removed": removed, "tracked": len(seen)}

    # -- worker ----------------------------------------------------------------------

    async def process_one(self) -> str | None:
        """Process the next due row. Returns what happened, or None when nothing is due."""
        if self.client is None:
            return None
        row = self.store.next_due(self.clock())
        if row is None:
            return None
        try:
            if row.status == "deleting":
                return await self._process_delete(row)
            return await self._process_upsert(row)
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the queue
            log.exception("Unexpected error while processing %s", row.rel_path)
            now = self.clock()
            if row.status == "deleting":
                self.store.mark_delete_failed(
                    row.rel_path, f"internal error: {exc}", now,
                    now + self.settings.error_retry_seconds, row.queued_at,
                )
            else:
                self.store.mark_error(
                    row.rel_path, f"internal error: {exc}", now,
                    now + self.settings.error_retry_seconds, row.queued_at,
                )
            return "internal_error"

    async def _process_upsert(self, row: FileRow) -> str:
        rel = row.rel_path
        target = self.mapper.target_for(rel)
        st = await asyncio.to_thread(self._eligible_stat, rel)
        if st is None:
            self.store.mark_deleting(rel, self.clock(), 0)
            return "gone"
        if target is None:
            return self._settle_excluded(row)
        if (st.st_size, st.st_mtime_ns) != (row.size, row.mtime_ns):
            self.store.reschedule(rel, st.st_size, st.st_mtime_ns, self.clock(), self._debounce)
            return "rescheduled"
        path = self.drive.abs_path(rel)
        if st.st_size > self.settings.max_extract_bytes:
            limit_mb = self.settings.max_extract_mb
            self.store.mark_error(
                rel, f"file is larger than MAX_EXTRACT_MB ({limit_mb} MB)", self.clock(), None,
                row.queued_at,
            )
            return "extract_failed"

        digest = await asyncio.to_thread(sha256_file, path)
        if digest == row.sha256:
            log.info("Unchanged content, skipping %s", rel)
            self.store.mark_synced(rel, digest, self.clock(), row.queued_at)
            return "skipped"
        try:
            text = await asyncio.to_thread(extract_full_text, path, self.settings.max_extract_bytes)
        except ExtractionError as exc:
            self.store.mark_error(rel, str(exc), self.clock(), None, row.queued_at)
            return "extract_failed"
        if not text.strip():
            self.store.mark_error(rel, "no extractable text", self.clock(), None, row.queued_at)
            return "extract_failed"
        st_after = await asyncio.to_thread(self._eligible_stat, rel)
        if st_after is None or (st_after.st_size, st_after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            if st_after is not None:
                self.store.reschedule(
                    rel, st_after.st_size, st_after.st_mtime_ns, self.clock(), self._debounce
                )
            return "rescheduled"

        assert self.client is not None
        try:
            await self.client.retain(
                bank_id=target.bank_id,
                document_id=target.document_id,
                content=text,
                tags=list(target.tags),
                context=f"Dokumen dari Gerbang Drive: {rel}",
                timestamp=iso_time(st.st_mtime_ns / 1e9),
                metadata={
                    "source": "gerbang-drive",
                    "path": rel,
                    "sha256": digest,
                    "size": str(st.st_size),
                },
            )
        except HindsightError as exc:
            now = self.clock()
            retry_at = None if exc.status in PERMANENT_STATUSES else now + self.settings.error_retry_seconds
            log.warning("Retain failed for %s: %s", rel, exc)
            self.store.mark_error(rel, str(exc), now, retry_at, row.queued_at)
            return "retain_failed"
        now = self.clock()
        self.store.mark_synced(rel, digest, now, row.queued_at)
        self.store.set_meta("last_sync_at", iso_time(now))
        log.info("Retained %s -> bank %s (%d chars)", rel, target.bank_id, len(text))
        return "retained"

    def _settle_excluded(self, row: FileRow) -> str:
        """The file exists but is no longer an ingest target: stop processing, keep the document."""
        rel = row.rel_path
        if row.sha256:
            self.store.mark_synced(rel, row.sha256, row.synced_at or self.clock(), row.queued_at)
        else:
            self.store.drop(rel)  # never reached Hindsight, nothing to keep
        log.info("%s is no longer an ingest target; leaving its Hindsight document alone", rel)
        return "excluded"

    async def _process_delete(self, row: FileRow) -> str:
        rel = row.rel_path
        if await asyncio.to_thread(self._eligible_stat, rel):
            if self.mapper.target_for(rel) is None:
                return self._settle_excluded(row)
            self.enqueue_file(rel, force=True)  # the file is back; hash dedupe decides
            return "requeued"
        assert self.client is not None
        try:
            existed = await self.client.delete_document(
                bank_id=row.bank_id, document_id=row.document_id
            )
        except HindsightError as exc:
            now = self.clock()
            log.warning("Delete failed for %s: %s", rel, exc)
            self.store.mark_delete_failed(
                rel, str(exc), now, now + self.settings.error_retry_seconds, row.queued_at
            )
            return "delete_failed"
        self.store.finish_delete(rel, self.clock(), row.queued_at)
        log.info(
            "Deleted %s from bank %s%s", row.document_id, row.bank_id, "" if existed else " (was already gone)"
        )
        return "deleted"

    async def _run(self) -> None:
        next_scan = 0.0
        self.worker_running = True
        try:
            while True:
                try:
                    if self.clock() >= next_scan:
                        await asyncio.to_thread(self.scan)
                        next_scan = self.clock() + self.settings.scan_interval_seconds
                    assert self._wake is not None
                    self._wake.clear()
                    outcome = await self.process_one()
                    if outcome is not None:
                        if outcome in API_OUTCOMES and self.settings.request_interval_seconds > 0:
                            await self._sleep(self.settings.request_interval_seconds)
                        continue
                    due = self.store.next_due_time()
                    wake_at = next_scan if due is None else min(next_scan, due)
                    timeout = max(0.05, wake_at - self.clock())
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), timeout)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - keep the worker alive
                    log.exception("Ingest worker iteration failed")
                    await asyncio.sleep(IDLE_ERROR_PAUSE)
        finally:
            self.worker_running = False

    async def start(self) -> None:
        if not self.active:
            log.info("Auto-ingest inactive (INGEST_ENABLED=false or Hindsight URL/API key missing)")
            return
        from app.watcher import start_watcher

        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._observer = await asyncio.to_thread(start_watcher, self)
        self.watcher_running = self._observer is not None
        self._task = asyncio.create_task(self._run(), name="ingest-worker")
        log.info(
            "Auto-ingest started: watcher=%s, debounce=%ss, scan every %ss",
            "on" if self.watcher_running else "off (periodic scan only)",
            self._debounce,
            self.settings.scan_interval_seconds,
        )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._observer is not None:
            observer, self._observer = self._observer, None
            await asyncio.to_thread(_stop_observer, observer)
        self.watcher_running = False
        self._loop = None
        self._wake = None

    # -- status ----------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        summary = self.store.summary()
        counts = summary["by_status"]
        next_due = self.store.next_due_time()
        return {
            "ingest_active": self.active,
            "worker_running": self.worker_running,
            "watcher_running": self.watcher_running,
            "synced": counts.get("synced", 0),
            "pending": counts.get("pending", 0),
            "error": counts.get("error", 0),
            "deleting": counts.get("deleting", 0),
            "total_tracked": sum(counts.values()),
            "last_sync_at": summary["last_sync_at"],
            "last_scan_at": summary["last_scan_at"],
            "next_work_at": iso_time(next_due) if next_due else None,
            "banks": summary["by_bank"],
            "recent_errors": [
                {
                    "path": e["path"],
                    "error": e["error"],
                    "retry_at": iso_time(e["retry_at"]) if e["retry_at"] else None,
                }
                for e in summary["recent_errors"]
            ],
            "project_banks": sorted(self.mapper.project_banks),
        }


def _stop_observer(observer: Any) -> None:
    observer.stop()
    observer.join(timeout=5)
