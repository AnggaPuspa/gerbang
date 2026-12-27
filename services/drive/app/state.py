"""SQLite state: one row per tracked Drive file. The table doubles as the ingest queue.

Row lifecycle (status):
    pending   waiting for debounce/stability, then extract + retain
    synced    Hindsight holds the content whose hash is in ``sha256``
    error     last attempt failed; ``not_before`` is set when a retry is scheduled
    deleting  file is gone; the document must be deleted from Hindsight

A row has work scheduled whenever ``not_before`` is not NULL. ``queued_at`` acts as
a generation stamp: the worker passes the value it read back when it finishes, and
if a newer event re-queued the row in the meantime, the newer state wins.

``sha256`` is the hash of the content Hindsight currently holds. It is only set on
a successful retain, so a non-NULL value means a remote document exists.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    rel_path    TEXT PRIMARY KEY,
    bank_id     TEXT NOT NULL,
    document_id TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('pending', 'synced', 'error', 'deleting')),
    size        INTEGER,
    mtime_ns    INTEGER,
    sha256      TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT,
    not_before  REAL,
    queued_at   REAL,
    synced_at   REAL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_not_before ON files (not_before) WHERE not_before IS NOT NULL;
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class FileRow:
    rel_path: str
    bank_id: str
    document_id: str
    status: str
    size: int | None
    mtime_ns: int | None
    sha256: str | None
    attempts: int
    last_error: str | None
    not_before: float | None
    queued_at: float | None
    synced_at: float | None
    updated_at: float


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class StateStore:
    """Thread-safe wrapper around one SQLite connection.

    MCP tools run in worker threads and watchdog delivers events on its own thread,
    so every statement runs under a lock.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        try:
            if str(path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except (OSError, sqlite3.OperationalError) as exc:
            raise RuntimeError(
                f"Cannot open the state database at {self.path} ({exc}). The state folder must be "
                "writable by uid 1000; on the host run: chown -R 1000:1000 ./state"
            ) from exc

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _exec(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    @staticmethod
    def _row(row: sqlite3.Row | None) -> FileRow | None:
        return FileRow(**dict(row)) if row is not None else None

    # -- reads ---------------------------------------------------------------------

    def get(self, rel: str) -> FileRow | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM files WHERE rel_path = ?", (rel,)).fetchone()
        return self._row(row)

    def all_rows(self) -> dict[str, FileRow]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM files").fetchall()
        return {r["rel_path"]: FileRow(**dict(r)) for r in rows}

    def rows_under(self, prefix: str) -> list[FileRow]:
        if not prefix:
            return list(self.all_rows().values())
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM files WHERE rel_path = ? OR rel_path LIKE ? ESCAPE '\\'",
                (prefix, _escape_like(prefix) + "/%"),
            ).fetchall()
        return [FileRow(**dict(r)) for r in rows]

    def next_due(self, now: float) -> FileRow | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM files WHERE not_before IS NOT NULL AND not_before <= ? "
                "ORDER BY not_before, rel_path LIMIT 1",
                (now,),
            ).fetchone()
        return self._row(row)

    def next_due_time(self) -> float | None:
        with self._lock:
            value = self._conn.execute(
                "SELECT MIN(not_before) FROM files WHERE not_before IS NOT NULL"
            ).fetchone()[0]
        return value

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def summary(self, recent_errors: int = 10) -> dict[str, Any]:
        with self._lock:
            by_status = dict(
                self._conn.execute("SELECT status, COUNT(*) FROM files GROUP BY status").fetchall()
            )
            by_bank: dict[str, dict[str, int]] = {}
            for bank, status, count in self._conn.execute(
                "SELECT bank_id, status, COUNT(*) FROM files GROUP BY bank_id, status"
            ).fetchall():
                by_bank.setdefault(bank, {})[status] = count
            errors = self._conn.execute(
                "SELECT rel_path, last_error, not_before FROM files WHERE status = 'error' "
                "ORDER BY updated_at DESC LIMIT ?",
                (recent_errors,),
            ).fetchall()
            last_sync = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'last_sync_at'"
            ).fetchone()
            last_scan = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'last_scan_at'"
            ).fetchone()
        return {
            "by_status": by_status,
            "by_bank": by_bank,
            "recent_errors": [
                {"path": r["rel_path"], "error": r["last_error"], "retry_at": r["not_before"]}
                for r in errors
            ],
            "last_sync_at": last_sync[0] if last_sync else None,
            "last_scan_at": last_scan[0] if last_scan else None,
        }

    # -- writes --------------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def enqueue(
        self,
        rel: str,
        bank_id: str,
        document_id: str,
        size: int,
        mtime_ns: int,
        now: float,
        delay: float,
    ) -> None:
        """Insert or re-queue a file as pending. Keeps ``sha256`` and ``synced_at``."""
        self._exec(
            "INSERT INTO files (rel_path, bank_id, document_id, status, size, mtime_ns, attempts, "
            "                   last_error, not_before, queued_at, updated_at) "
            "VALUES (?, ?, ?, 'pending', ?, ?, 0, NULL, ?, ?, ?) "
            "ON CONFLICT(rel_path) DO UPDATE SET bank_id = excluded.bank_id, "
            "  document_id = excluded.document_id, status = 'pending', size = excluded.size, "
            "  mtime_ns = excluded.mtime_ns, attempts = 0, last_error = NULL, "
            "  not_before = excluded.not_before, queued_at = excluded.queued_at, "
            "  updated_at = excluded.updated_at",
            (rel, bank_id, document_id, size, mtime_ns, now + delay, now, now),
        )

    def reschedule(self, rel: str, size: int, mtime_ns: int, now: float, delay: float) -> None:
        """File is still changing: remember the new stat and wait another debounce."""
        self._exec(
            "UPDATE files SET size = ?, mtime_ns = ?, not_before = ?, updated_at = ? "
            "WHERE rel_path = ?",
            (size, mtime_ns, now + delay, now, rel),
        )

    def mark_synced(self, rel: str, sha256: str, now: float, generation: float | None) -> None:
        self._exec(
            "UPDATE files SET sha256 = ?, synced_at = ?, updated_at = ?, "
            "  status     = CASE WHEN queued_at IS ? THEN 'synced' ELSE status END, "
            "  not_before = CASE WHEN queued_at IS ? THEN NULL ELSE not_before END, "
            "  attempts   = CASE WHEN queued_at IS ? THEN 0 ELSE attempts END, "
            "  last_error = CASE WHEN queued_at IS ? THEN NULL ELSE last_error END "
            "WHERE rel_path = ?",
            (sha256, now, now, generation, generation, generation, generation, rel),
        )

    def mark_error(
        self, rel: str, error: str, now: float, retry_at: float | None, generation: float | None
    ) -> None:
        """Record a failed ingest. ``retry_at=None`` means wait for a change or a trigger."""
        self._exec(
            "UPDATE files SET status = 'error', last_error = ?, attempts = attempts + 1, "
            "  not_before = ?, updated_at = ? WHERE rel_path = ? AND queued_at IS ?",
            (error[:500], retry_at, now, rel, generation),
        )

    def mark_deleting(self, rel: str, now: float, delay: float) -> None:
        """The file is gone. Drop rows that never reached Hindsight; schedule a delete otherwise."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "DELETE FROM files WHERE rel_path = ? AND sha256 IS NULL", (rel,)
                )
                self._conn.execute(
                    "UPDATE files SET status = 'deleting', attempts = 0, last_error = NULL, "
                    "  not_before = ?, queued_at = ?, updated_at = ? "
                    "WHERE rel_path = ? AND status != 'deleting'",
                    (now + delay, now, now, rel),
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def mark_delete_failed(
        self, rel: str, error: str, now: float, retry_at: float, generation: float | None
    ) -> None:
        self._exec(
            "UPDATE files SET last_error = ?, attempts = attempts + 1, not_before = ?, "
            "  updated_at = ? WHERE rel_path = ? AND status = 'deleting' AND queued_at IS ?",
            (error[:500], retry_at, now, rel, generation),
        )

    def finish_delete(self, rel: str, now: float, generation: float | None) -> None:
        """Remote document is gone. Drop the row, unless the file came back meanwhile."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "DELETE FROM files WHERE rel_path = ? AND status = 'deleting' AND queued_at IS ?",
                    (rel, generation),
                )
                self._conn.execute(
                    "UPDATE files SET sha256 = NULL, synced_at = NULL, updated_at = ? "
                    "WHERE rel_path = ?",
                    (now, rel),
                )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def drop(self, rel: str) -> None:
        self._exec("DELETE FROM files WHERE rel_path = ?", (rel,))
