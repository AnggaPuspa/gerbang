"""Read-only access to gerbang-drive's ``bridge.db`` (WAL SQLite).

Never writes. Failures to read are returned as a typed ``BridgeReport`` with
``error`` set, so the monitor can report them instead of crashing.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.config import COURSES_BANK, NOTES_BANK

BANKS: tuple[str, ...] = (COURSES_BANK, NOTES_BANK)
MAX_ERROR_CHARS = 200

_GENERIC_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+\S+|\b\d{6,}:[A-Za-z0-9_\-]{20,}|"
    r"(?i:(?:api[_-]?key|token|secret|password)\s*[=:]\s*\S+))"
)


class BridgeUnreadable(Exception):
    """bridge.db could not be opened or queried."""


@dataclass(frozen=True)
class FileProblem:
    rel_path: str
    bank_id: str
    attempts: int = 0
    last_error: str = ""
    since: float | None = None


@dataclass(frozen=True)
class BridgeReport:
    # counts[bank_id][status] -> n; failed = status 'error'
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    stuck: tuple[FileProblem, ...] = ()
    failed: tuple[FileProblem, ...] = ()
    error: str | None = None  # set when the DB is unreadable

    @property
    def readable(self) -> bool:
        return self.error is None

    def count(self, bank_id: str, status: str) -> int:
        return self.counts.get(bank_id, {}).get(status, 0)

    @property
    def pending_total(self) -> int:
        return sum(self.count(b, "pending") for b in self.counts)

    @property
    def failed_total(self) -> int:
        return sum(self.count(b, "error") for b in self.counts)


def sanitize_error(
    text: str | None, redact: Callable[[str], str] | None = None, limit: int = MAX_ERROR_CHARS
) -> str:
    """Redact secrets and truncate a ``last_error`` value."""
    if not text:
        return ""
    out = " ".join(str(text).split())
    if redact is not None:
        out = redact(out)
    out = _GENERIC_SECRET.sub("[REDACTED]", out)
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def _uri(path: str, query: str) -> str:
    return f"{Path(path).resolve().as_uri()}?{query}"


def _open_one(path: str, query: str) -> sqlite3.Connection:
    conn = sqlite3.connect(_uri(path, query), uri=True, timeout=5)
    try:
        conn.execute("PRAGMA query_only=ON")
        # Force a real read so open failures (e.g. WAL/shm) surface now.
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except Exception:
        conn.close()
        raise
    return conn


def open_readonly(path: str) -> sqlite3.Connection:
    """Open ``mode=ro``; fall back to ``mode=ro&immutable=1`` on a read-only mount."""
    if not Path(path).is_file():
        raise BridgeUnreadable(f"file not found: {path}")
    try:
        return _open_one(path, "mode=ro")
    except sqlite3.Error as first:
        try:
            return _open_one(path, "mode=ro&immutable=1")
        except sqlite3.Error as second:
            raise BridgeUnreadable(f"{first}; immutable fallback: {second}") from second


@dataclass(frozen=True)
class CourseScan:
    # course name -> (files, synced); files exclude 'deleting' rows
    courses: dict[str, tuple[int, int]] = field(default_factory=dict)
    error: str | None = None  # set when the DB is unreadable

    @property
    def readable(self) -> bool:
        return self.error is None


def list_course_folders(path: str, bank_folder: str = COURSES_BANK) -> CourseScan:
    """Count files per course folder under ``bank_folder``; never raises."""
    from app.study.courses import matkul_of  # lazy: courses imports this module

    try:
        conn = open_readonly(path)
    except BridgeUnreadable as exc:
        return CourseScan(error=sanitize_error(str(exc)))
    try:
        totals: dict[str, list[int]] = {}
        for rel_path, status in conn.execute(
            "SELECT rel_path, status FROM files WHERE bank_id = ? AND status != 'deleting'",
            (bank_folder,),
        ):
            rel = str(rel_path or "")
            # rel_path may or may not already include the bank folder prefix
            full = rel if rel.startswith(f"{bank_folder}/") else f"{bank_folder}/{rel}"
            name = matkul_of(full)
            if name is None or name.startswith("_"):  # _lms, _materi: bot-managed
                continue
            entry = totals.setdefault(name, [0, 0])
            entry[0] += 1
            if status == "synced":
                entry[1] += 1
        return CourseScan(courses={k: (v[0], v[1]) for k, v in totals.items()})
    except Exception as exc:  # sqlite3.Error or odd row data; never raise
        return CourseScan(error=sanitize_error(f"query failed: {type(exc).__name__}"))
    finally:
        conn.close()


def read_bridge(
    path: str,
    stuck_minutes: int,
    *,
    now: float | None = None,
    redact: Callable[[str], str] | None = None,
    banks: tuple[str, ...] = BANKS,
) -> BridgeReport:
    """Query bridge.db; never raises. Unreadable DB -> report with ``error``."""
    now_epoch = time.time() if now is None else now
    stuck_seconds = max(0, stuck_minutes) * 60
    marks = ",".join("?" for _ in banks)
    try:
        conn = open_readonly(path)
    except BridgeUnreadable as exc:
        return BridgeReport(error=sanitize_error(str(exc), redact))
    try:
        counts: dict[str, dict[str, int]] = {b: {} for b in banks}
        for bank, status, n in conn.execute(
            f"SELECT bank_id, status, COUNT(*) FROM files "
            f"WHERE bank_id IN ({marks}) GROUP BY bank_id, status",
            banks,
        ):
            counts[bank][status] = n

        stuck = tuple(
            FileProblem(rel_path=r, bank_id=b, since=since)
            for r, b, since in conn.execute(
                f"SELECT rel_path, bank_id, COALESCE(queued_at, updated_at) AS since "
                f"FROM files WHERE bank_id IN ({marks}) AND status = 'pending' "
                f"AND COALESCE(queued_at, updated_at) < ? ORDER BY since",
                (*banks, now_epoch - stuck_seconds),
            )
        )
        failed = tuple(
            FileProblem(
                rel_path=r,
                bank_id=b,
                attempts=int(a or 0),
                last_error=sanitize_error(e, redact),
            )
            for r, b, a, e in conn.execute(
                f"SELECT rel_path, bank_id, attempts, last_error FROM files "
                f"WHERE bank_id IN ({marks}) AND status = 'error' ORDER BY rel_path",
                banks,
            )
        )
        return BridgeReport(counts=counts, stuck=stuck, failed=failed)
    except sqlite3.Error as exc:
        return BridgeReport(error=sanitize_error(f"query failed: {exc}", redact))
    finally:
        conn.close()
