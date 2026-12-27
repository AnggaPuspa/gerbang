"""SQLite storage for LMS data (``/state/lms.db``), separate from the main Store.

Tables: course, assignment, schedule, notified (ledger), sync_state. The schema
is versioned with ``PRAGMA user_version``; add new steps to ``MIGRATIONS``.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from typing import Iterable

from app.lms.models import Assignment, Course, Material, ScheduleEntry

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE course (
        id INTEGER PRIMARY KEY,
        shortname TEXT NOT NULL,
        fullname TEXT NOT NULL
    );
    CREATE TABLE assignment (
        id TEXT PRIMARY KEY,
        course_id INTEGER NOT NULL,
        course_name TEXT NOT NULL,
        name TEXT NOT NULL,
        deadline_ts INTEGER NOT NULL,
        url TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE schedule (
        course_id INTEGER NOT NULL,
        course_name TEXT NOT NULL,
        day INTEGER NOT NULL,
        start TEXT NOT NULL,
        end TEXT NOT NULL DEFAULT '',
        room TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (course_id, day, start)
    );
    CREATE TABLE notified (
        assignment_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        deadline_ts INTEGER NOT NULL,
        claimed_ts INTEGER NOT NULL,
        PRIMARY KEY (assignment_id, stage, deadline_ts)
    );
    CREATE TABLE sync_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # v2: content ledger for course materials (Phase 4).
    """
    CREATE TABLE material (
        key TEXT PRIMARY KEY,
        course_id INTEGER NOT NULL,
        course_name TEXT NOT NULL,
        section TEXT NOT NULL DEFAULT '',
        module_name TEXT NOT NULL,
        modname TEXT NOT NULL DEFAULT '',
        file_name TEXT NOT NULL DEFAULT '',
        file_url TEXT NOT NULL DEFAULT '',
        file_size INTEGER NOT NULL DEFAULT 0,
        mimetype TEXT NOT NULL DEFAULT '',
        time_modified INTEGER NOT NULL DEFAULT 0,
        first_seen_ts INTEGER NOT NULL,
        baseline INTEGER NOT NULL DEFAULT 0,
        download_state TEXT NOT NULL DEFAULT '',
        download_path TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0
    );
    """,
    # v3: lecturer names per schedule slot (Phase 6).
    """
    ALTER TABLE schedule ADD COLUMN teacher TEXT NOT NULL DEFAULT '';
    """,
    # v4: semester hints per course for the Drive folder structure.
    """
    ALTER TABLE course ADD COLUMN idnumber TEXT NOT NULL DEFAULT '';
    ALTER TABLE course ADD COLUMN category TEXT NOT NULL DEFAULT '';
    ALTER TABLE course ADD COLUMN startdate INTEGER NOT NULL DEFAULT 0;
    """,
)


class LmsStore:
    """Thread-safe wrapper around one SQLite connection."""

    def __init__(self, path: str) -> None:
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._migrate()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _migrate(self) -> None:
        with self._lock:
            current = self._conn.execute("PRAGMA user_version").fetchone()[0]
            for version in range(current, len(MIGRATIONS)):
                self._conn.executescript(MIGRATIONS[version])
                self._conn.execute(f"PRAGMA user_version = {version + 1}")
            self._conn.commit()

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    # --- sync_state ----------------------------------------------------------

    def get_state(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM sync_state WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    def set_state(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (key, value)
            )
            self._conn.commit()

    def delete_state(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sync_state WHERE key = ?", (key,))
            self._conn.commit()

    # --- snapshot tables -----------------------------------------------------

    def replace_courses(self, courses: Iterable[Course]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM course")
            self._conn.executemany(
                "INSERT INTO course (id, shortname, fullname, idnumber, category, startdate) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(c.id, c.shortname, c.fullname, c.idnumber, c.category, c.startdate) for c in courses],
            )
            self._conn.commit()

    def list_courses(self) -> list[Course]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, shortname, fullname, idnumber, category, startdate "
                "FROM course ORDER BY fullname, id"
            ).fetchall()
        return [
            Course(
                r["id"], r["shortname"], r["fullname"],
                idnumber=r["idnumber"], category=r["category"], startdate=r["startdate"],
            )
            for r in rows
        ]

    def replace_assignments(self, items: Iterable[Assignment]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM assignment")
            self._conn.executemany(
                "INSERT OR REPLACE INTO assignment "
                "(id, course_id, course_name, name, deadline_ts, url) VALUES (?, ?, ?, ?, ?, ?)",
                [(a.id, a.course_id, a.course_name, a.name, a.deadline_ts, a.url) for a in items],
            )
            self._conn.commit()

    def list_assignments(self) -> list[Assignment]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM assignment ORDER BY deadline_ts, id"
            ).fetchall()
        return [
            Assignment(r["id"], r["course_id"], r["course_name"], r["name"], r["deadline_ts"], r["url"])
            for r in rows
        ]

    def replace_schedule(self, entries: Iterable[ScheduleEntry]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM schedule")
            self._conn.executemany(
                "INSERT OR REPLACE INTO schedule "
                "(course_id, course_name, day, start, end, room, teacher) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (e.course_id, e.course_name, e.day, e.start, e.end, e.room, e.teacher)
                    for e in entries
                ],
            )
            self._conn.commit()

    def list_schedule(self, day: int | None = None) -> list[ScheduleEntry]:
        query = "SELECT * FROM schedule"
        args: tuple[int, ...] = ()
        if day is not None:
            query += " WHERE day = ?"
            args = (day,)
        with self._lock:
            rows = self._conn.execute(query + " ORDER BY day, start, course_id", args).fetchall()
        return [
            ScheduleEntry(
                r["course_id"], r["course_name"], r["day"], r["start"], r["end"], r["room"],
                r["teacher"],
            )
            for r in rows
        ]

    # --- notification ledger -------------------------------------------------

    def claim(self, assignment_id: str, stage: str, deadline_ts: int, now_ts: int) -> bool:
        """Atomically record a stage as notified. False if it was already claimed."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO notified (assignment_id, stage, deadline_ts, claimed_ts) "
                "VALUES (?, ?, ?, ?)",
                (assignment_id, stage, deadline_ts, now_ts),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def release(self, assignment_id: str, stage: str, deadline_ts: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM notified WHERE assignment_id = ? AND stage = ? AND deadline_ts = ?",
                (assignment_id, stage, deadline_ts),
            )
            self._conn.commit()

    def is_claimed(self, assignment_id: str, stage: str, deadline_ts: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM notified WHERE assignment_id = ? AND stage = ? AND deadline_ts = ?",
                (assignment_id, stage, deadline_ts),
            ).fetchone()
        return row is not None

    def prune_ledger(self, before_deadline_ts: int) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM notified WHERE deadline_ts < ?", (before_deadline_ts,)
            )
            self._conn.commit()
            return cur.rowcount

    # --- materials ledger ----------------------------------------------------

    def upsert_materials(self, items: Iterable[Material], now_ts: int, *, baseline: bool) -> list[str]:
        """Insert unknown items, refresh metadata of known ones. Returns the new keys.

        ``baseline`` marks items seen on the first run: they are tracked but
        never downloaded.
        """
        new_keys: list[str] = []
        with self._lock:
            for m in items:
                row = self._conn.execute(
                    "SELECT 1 FROM material WHERE key = ?", (m.key,)
                ).fetchone()
                values = (
                    m.course_id, m.course_name, m.section, m.module_name, m.modname,
                    m.file_name, m.file_url, m.file_size, m.mimetype, m.time_modified,
                )  # fmt: skip
                if row is None:
                    self._conn.execute(
                        "INSERT INTO material (course_id, course_name, section, module_name, "
                        "modname, file_name, file_url, file_size, mimetype, time_modified, "
                        "key, first_seen_ts, baseline) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (*values, m.key, now_ts, 1 if baseline else 0),
                    )
                    new_keys.append(m.key)
                else:
                    self._conn.execute(
                        "UPDATE material SET course_id=?, course_name=?, section=?, "
                        "module_name=?, modname=?, file_name=?, file_url=?, file_size=?, "
                        "mimetype=?, time_modified=? WHERE key=?",
                        (*values, m.key),
                    )
            self._conn.commit()
        return new_keys

    def list_materials(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM material ORDER BY first_seen_ts DESC, course_name, module_name, key"
            ).fetchall()

    def pending_downloads(self, max_attempts: int, limit: int) -> list[sqlite3.Row]:
        """Post-baseline file items not yet downloaded or given up on."""
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM material WHERE baseline = 0 AND file_url != '' "
                "AND download_state IN ('', 'failed') AND attempts < ? "
                "ORDER BY first_seen_ts, key LIMIT ?",
                (max_attempts, limit),
            ).fetchall()

    def set_download(self, key: str, state: str, path: str = "", *, attempt: bool = False) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE material SET download_state = ?, download_path = ?, "
                "attempts = attempts + ? WHERE key = ?",
                (state, path, 1 if attempt else 0, key),
            )
            self._conn.commit()
