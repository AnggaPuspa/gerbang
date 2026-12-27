"""bot.db schema and queries.

Synchronous sqlite3 (WAL). Operations are tiny, so calling them directly from
async handlers is fine. A lock guards the shared connection.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.memory.history import AnswerState, Turn, session_is_active, truncate_answer
from app.store_attachments import SESSION_ATTACHMENT_DDL
from app.store_summary import SESSION_SUMMARY_DDL
from app.tz import LOCAL_TZ

ASK_MESSAGE_KEEP_DAYS = 30
SCHEMA_VERSION = 5
V3_VERSION = 3
_ID_CHUNK = 500
CAPTURE_KINDS = ("text", "link", "forward", "voice", "photo")

log = logging.getLogger(__name__)

_CAPTURED_V2 = """
CREATE TABLE IF NOT EXISTS captured_messages (
    tg_message_id  INTEGER PRIMARY KEY,
    rel_path       TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('text','link','forward')),
    preview        TEXT NOT NULL,
    captured_at    TEXT NOT NULL,
    deleted_at     TEXT
);
"""

_CAPTURED_V3_BODY = """(
    tg_message_id  INTEGER PRIMARY KEY,
    rel_path       TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('text','link','forward','voice','photo')),
    preview        TEXT NOT NULL,
    captured_at    TEXT NOT NULL,
    deleted_at     TEXT
)"""

_CAPTURED_INDEX = """
CREATE INDEX IF NOT EXISTS idx_captured_messages_captured_at
    ON captured_messages (captured_at);
"""

_CAPTURED_COLUMNS = "tg_message_id, rel_path, kind, preview, captured_at, deleted_at"

_ROUTINE_DDL = """
CREATE TABLE IF NOT EXISTS routine (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    kind           TEXT NOT NULL CHECK (kind IN ('reminder','memory','study','brief','lms','agent')),
    sched_kind     TEXT NOT NULL CHECK (sched_kind IN ('once','daily','weekly')),
    sched_tz       TEXT NOT NULL,
    sched_time     TEXT NOT NULL CHECK (sched_time GLOB '[0-2][0-9]:[0-5][0-9]'),
    sched_date     TEXT,
    sched_weekdays INTEGER NOT NULL DEFAULT 0 CHECK (sched_weekdays BETWEEN 0 AND 127),
    purpose        TEXT NOT NULL DEFAULT '' CHECK (length(purpose) <= 1000),
    bank_scope     TEXT NOT NULL CHECK (bank_scope IN ('all','list','none')),
    banks          TEXT NOT NULL DEFAULT '[]',
    status         TEXT NOT NULL CHECK (status IN ('active','paused','done')),
    next_run_at    INTEGER,
    last_run_at    INTEGER,
    last_result    TEXT CHECK (last_result IN ('ok','failed','skipped','missed')),
    created_at     INTEGER NOT NULL,
    updated_at     INTEGER NOT NULL,
    CHECK ((sched_kind = 'once') = (sched_date IS NOT NULL)),
    CHECK ((sched_kind = 'weekly') = (sched_weekdays != 0)),
    CHECK (status != 'active' OR next_run_at IS NOT NULL)
);
"""

_V3_TABLES = _ROUTINE_DDL + """

CREATE INDEX IF NOT EXISTS idx_routine_due ON routine (status, next_run_at);

CREATE TABLE IF NOT EXISTS routine_run (
    routine_id    INTEGER NOT NULL REFERENCES routine(id) ON DELETE CASCADE,
    scheduled_at  INTEGER NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('claimed','sent','failed','skipped','missed')),
    late_seconds  INTEGER NOT NULL DEFAULT 0,
    claimed_at    INTEGER NOT NULL,
    finished_at   INTEGER,
    detail        TEXT,
    PRIMARY KEY (routine_id, scheduled_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS routine_draft (
    id               TEXT PRIMARY KEY,
    payload          TEXT NOT NULL,
    card_message_id  INTEGER,
    state            TEXT NOT NULL CHECK (state IN ('open','saved','cancelled')),
    routine_id       INTEGER,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS routine_prompt (
    message_id  INTEGER PRIMARY KEY,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('draft','routine')),
    target_id   TEXT NOT NULL,
    field       TEXT NOT NULL CHECK (field IN ('desc','schedule','purpose','banks','name')),
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS capture_retry (
    message_id          INTEGER PRIMARY KEY,
    media_kind          TEXT NOT NULL CHECK (media_kind IN ('voice','audio','photo')),
    file_id             TEXT NOT NULL,
    caption             TEXT,
    progress_message_id INTEGER,
    created_at          INTEGER NOT NULL
);
"""

_ASK_ANSWER_NEW_COLUMNS = (
    ("bank_id", "TEXT"),
    ("turn_seq", "INTEGER"),
    ("question_message_id", "INTEGER"),
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS active_quiz (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    quiz_message_id  INTEGER NOT NULL,
    question         TEXT NOT NULL,
    expected_answer  TEXT NOT NULL,
    sources          TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    answered_at      TEXT
);

CREATE TABLE IF NOT EXISTS study_history (
    memory_id   TEXT PRIMARY KEY,
    bank_id     TEXT NOT NULL,
    used_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_state (
    check_key     TEXT PRIMARY KEY,
    fingerprint   TEXT NOT NULL,
    is_failing    INTEGER NOT NULL,
    last_sent_at  TEXT,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS key_cooldowns (
    key_index       INTEGER PRIMARY KEY,
    cooldown_until  REAL NOT NULL,
    reason          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ask_session (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    session_id     TEXT NOT NULL,
    bank_id        TEXT,
    created_at     TEXT NOT NULL,
    last_active_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ask_turn (
    session_id TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    question   TEXT NOT NULL,
    answer     TEXT NOT NULL,
    PRIMARY KEY (session_id, seq)
);

CREATE TABLE IF NOT EXISTS ask_answer_message (
    message_id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


_AGENT_TABLES = """
CREATE TABLE IF NOT EXISTS agent_turn (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    role       TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content    TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_pending (
    token      TEXT PRIMARY KEY,
    tool       TEXT NOT NULL,
    args       TEXT NOT NULL,
    summary    TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""

class MigrationError(Exception):
    """Schema migration failed. ``step`` names the failing step, never row content."""

    def __init__(self, step: str) -> None:
        super().__init__(f"schema migration failed at step: {step}")
        self.step = step


# Test seam: called with the step name at the start of each migration step.
_MIGRATION_HOOK: Callable[[str], None] | None = None


def _split_statements(script: str) -> list[str]:
    """Split a script of simple statements (no triggers) on ';'."""
    return [s.strip() for s in script.split(";") if s.strip()]


@dataclass(frozen=True, slots=True)
class Capture:
    tg_message_id: int
    rel_path: str
    kind: str
    preview: str
    captured_at: str  # ISO-8601 with +08:00
    deleted_at: str | None = None


@dataclass(frozen=True, slots=True)
class ActiveQuiz:
    quiz_message_id: int
    question: str
    expected_answer: str
    sources: list[str]
    created_at: str
    answered_at: str | None = None


@dataclass(frozen=True, slots=True)
class AskSession:
    session_id: str
    bank_id: str | None
    created_at: str
    last_active_at: str


@dataclass(frozen=True, slots=True)
class AnswerRecord:
    message_id: int
    session_id: str
    bank_id: str | None
    turn_seq: int | None
    question_message_id: int | None


@dataclass(frozen=True, slots=True)
class ExpiredSession:
    last_message_id: int | None


@dataclass(frozen=True, slots=True)
class AlertState:
    check_key: str
    fingerprint: str
    is_failing: bool
    last_sent_at: str | None  # ISO-8601 local zone, None if never sent
    updated_at: str


@dataclass(frozen=True, slots=True)
class DayCounts:
    captured: int  # all captures made that local day (including deleted)
    deleted: int  # of those, how many are marked deleted


def to_local_iso(moment: datetime) -> str:
    """Format an aware datetime as ISO-8601 in the configured zone, seconds precision."""
    if moment.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return moment.astimezone(LOCAL_TZ).isoformat(timespec="seconds")


def _row_to_capture(row: sqlite3.Row) -> Capture:
    return Capture(
        tg_message_id=row["tg_message_id"],
        rel_path=row["rel_path"],
        kind=row["kind"],
        preview=row["preview"],
        captured_at=row["captured_at"],
        deleted_at=row["deleted_at"],
    )


def _row_to_alert_state(row: sqlite3.Row) -> AlertState:
    return AlertState(
        check_key=row["check_key"],
        fingerprint=row["fingerprint"],
        is_failing=bool(row["is_failing"]),
        last_sent_at=row["last_sent_at"],
        updated_at=row["updated_at"],
    )


class Store:
    """Thin wrapper over the bot.db connection."""

    def __init__(self, path: str) -> None:
        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._path = path
        try:
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE; commit on success, roll back on any exception.
        Holds the store lock for the whole block."""
        with self._lock:
            self._conn.commit()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.rollback()
                raise
            else:
                self._conn.commit()

    def _table_exists(self, name: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        return row is not None

    def _add_ask_answer_columns(self) -> None:
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(ask_answer_message)")}
        for column, ctype in _ASK_ANSWER_NEW_COLUMNS:
            if column not in have:
                self._conn.execute(
                    f"ALTER TABLE ask_answer_message ADD COLUMN {column} {ctype}"
                )

    def _migrate(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            empty = version == 0 and not self._table_exists("captured_messages")
            self._conn.executescript(_SCHEMA)  # v2 tables except captured_messages
            if empty:
                self._create_v3_fresh()
                self._migrate_v3_to_v4()
                self._migrate_v4_to_v5()
                self._ensure_agent_tables()
                return
            self._conn.executescript(_CAPTURED_V2)  # no-op when present
            self._conn.executescript(_CAPTURED_INDEX)
            if version < V3_VERSION:
                self._migrate_v2_to_v3()
            else:
                self._conn.executescript(_V3_TABLES)
                self._conn.commit()
            if version < 4:
                self._migrate_v3_to_v4()
            if version < SCHEMA_VERSION:
                self._migrate_v4_to_v5()
            self._allow_routine_kinds("lms", "agent")
            self._ensure_agent_tables()

    def _migrate_v3_to_v4(self) -> None:
        """v4 adds ``session_attachment`` (metadata only). Additive, so no backup is needed."""
        try:
            self._step("create_session_attachment")
            with self.transaction() as conn:
                for stmt in _split_statements(SESSION_ATTACHMENT_DDL):
                    conn.execute(stmt)
                conn.execute("PRAGMA user_version=4")
        except Exception as exc:
            log.error("schema v4 migration failed")
            raise MigrationError("create_session_attachment") from exc

    def _migrate_v4_to_v5(self) -> None:
        """v5 adds ``session_summary`` (one compacted summary row). Additive, so no backup is needed."""
        try:
            self._step("create_session_summary")
            with self.transaction() as conn:
                conn.execute(SESSION_SUMMARY_DDL)
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except Exception as exc:
            log.error("schema v5 migration failed")
            raise MigrationError("create_session_summary") from exc

    def _ensure_agent_tables(self) -> None:
        """Idempotent agent tables, created on every start (no version bump)."""
        self._conn.executescript(_AGENT_TABLES)
        self._conn.commit()

    def _allow_routine_kinds(self, *kinds: str) -> None:
        """Widen the ``routine.kind`` CHECK to accept ``kinds`` (idempotent, no version bump).

        Older databases were created without some kinds. The table is rebuilt once,
        in one transaction, after backups (`bot.db.pre-lms.bak` when `lms` is
        missing, `bot.db.pre-agent.bak` when `agent` is missing). Fresh databases
        already have the wider constraint.
        """
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'routine'"
        ).fetchone()
        sql = (row["sql"] or "") if row is not None else ""
        missing = [k for k in kinds if f"'{k}'" not in sql]
        if row is None or not missing:
            return
        try:
            self._conn.commit()
            for kind in missing:
                self._backup(f"bot.db.pre-{kind}.bak")
            self._conn.execute("PRAGMA foreign_keys=OFF")
            try:
                with self.transaction() as conn:
                    conn.execute(
                        _ROUTINE_DDL.replace("IF NOT EXISTS routine (", "routine_new (", 1).rstrip().rstrip(";")
                    )
                    cols = [r["name"] for r in conn.execute("PRAGMA table_info(routine)")]
                    names = ", ".join(cols)
                    conn.execute(f"INSERT INTO routine_new ({names}) SELECT {names} FROM routine")
                    conn.execute("DROP TABLE routine")
                    conn.execute("ALTER TABLE routine_new RENAME TO routine")
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_routine_due ON routine (status, next_run_at)"
                    )
            finally:
                self._conn.execute("PRAGMA foreign_keys=ON")
        except Exception as exc:
            log.error("routine kind migration failed")
            raise MigrationError("allow_routine_kinds") from exc

    def _backup(self, filename: str) -> None:
        if self._path == ":memory:":
            return
        target = os.path.join(os.path.dirname(os.path.abspath(self._path)), filename)
        if os.path.exists(target):
            return
        tmp = target + ".tmp"
        if os.path.exists(tmp):
            os.unlink(tmp)
        dest = sqlite3.connect(tmp)
        try:
            self._conn.backup(dest)
        finally:
            dest.close()
        os.replace(tmp, target)

    def _create_v3_fresh(self) -> None:
        step = "create_v3"
        try:
            self._step(step)
            with self.transaction() as conn:
                conn.execute(f"CREATE TABLE captured_messages {_CAPTURED_V3_BODY}")
                for stmt in _split_statements(_CAPTURED_INDEX + _V3_TABLES):
                    conn.execute(stmt)
                self._add_ask_answer_columns()
                conn.execute(f"PRAGMA user_version={V3_VERSION}")
        except Exception as exc:
            log.error("schema v3 creation failed at step %s", step)
            raise MigrationError(step) from exc

    def _step(self, name: str) -> None:
        self._current_step = name
        if _MIGRATION_HOOK is not None:
            _MIGRATION_HOOK(name)

    def _backup_pre_v3(self) -> None:
        if self._path == ":memory:":
            return
        target = os.path.join(
            os.path.dirname(os.path.abspath(self._path)), "bot.db.pre-v3.bak"
        )
        if os.path.exists(target):
            return
        tmp = target + ".tmp"
        if os.path.exists(tmp):
            os.unlink(tmp)
        dest = sqlite3.connect(tmp)
        try:
            self._conn.backup(dest)
        finally:
            dest.close()
        os.replace(tmp, target)

    def _migrate_v2_to_v3(self) -> None:
        self._current_step = "backup"
        try:
            self._conn.commit()
            self._step("backup")
            self._backup_pre_v3()
            self._conn.execute("PRAGMA foreign_keys=OFF")
            try:
                with self.transaction() as conn:
                    self._step("rebuild_captured_messages")
                    conn.execute(f"CREATE TABLE captured_messages_new {_CAPTURED_V3_BODY}")
                    conn.execute(
                        f"INSERT INTO captured_messages_new ({_CAPTURED_COLUMNS}) "
                        f"SELECT {_CAPTURED_COLUMNS} FROM captured_messages"
                    )
                    old = conn.execute("SELECT COUNT(*) FROM captured_messages").fetchone()[0]
                    new = conn.execute(
                        "SELECT COUNT(*) FROM captured_messages_new"
                    ).fetchone()[0]
                    if old != new:
                        raise MigrationError("rebuild_captured_messages")
                    conn.execute("DROP TABLE captured_messages")
                    conn.execute(
                        "ALTER TABLE captured_messages_new RENAME TO captured_messages"
                    )
                    conn.execute(_CAPTURED_INDEX.strip().rstrip(";"))
                    self._step("create_tables")
                    for stmt in _split_statements(_V3_TABLES):
                        conn.execute(stmt)
                    self._step("alter_ask_answer_message")
                    self._add_ask_answer_columns()
                    self._step("set_version")
                    conn.execute(f"PRAGMA user_version={V3_VERSION}")
            finally:
                self._conn.execute("PRAGMA foreign_keys=ON")
        except Exception as exc:
            step = exc.step if isinstance(exc, MigrationError) else self._current_step
            log.error("schema v3 migration failed at step %s", step)
            if isinstance(exc, MigrationError):
                raise
            raise MigrationError(step) from exc

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Captures
    # ------------------------------------------------------------------

    def insert_capture(
        self,
        tg_message_id: int,
        rel_path: str,
        kind: str,
        preview: str,
        captured_at: str,
    ) -> bool:
        """Insert a capture. Returns False if tg_message_id already exists."""
        if kind not in CAPTURE_KINDS:
            raise ValueError(f"invalid capture kind: {kind!r}")
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO captured_messages "
                "(tg_message_id, rel_path, kind, preview, captured_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (tg_message_id, rel_path, kind, preview, captured_at),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def capture_exists(self, tg_message_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM captured_messages WHERE tg_message_id = ?",
                (tg_message_id,),
            ).fetchone()
        return row is not None

    def get_capture(self, tg_message_id: int) -> Capture | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM captured_messages WHERE tg_message_id = ?",
                (tg_message_id,),
            ).fetchone()
        return _row_to_capture(row) if row else None

    def latest_capture(self) -> Capture | None:
        """Latest non-deleted capture (captured_at, then tg_message_id)."""
        rows = self.last_captures(1)
        return rows[0] if rows else None

    def last_captures(self, limit: int = 5) -> list[Capture]:
        """Latest `limit` non-deleted captures, newest first."""
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM captured_messages WHERE deleted_at IS NULL "
                "ORDER BY captured_at DESC, tg_message_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_capture(r) for r in rows]

    def mark_deleted(self, tg_message_id: int, deleted_at: str) -> bool:
        """Set deleted_at on a present capture. False if unknown or already deleted."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE captured_messages SET deleted_at = ? "
                "WHERE tg_message_id = ? AND deleted_at IS NULL",
                (deleted_at, tg_message_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    # ------------------------------------------------------------------
    # Study history
    # ------------------------------------------------------------------

    def recent_study_ids(self, bank_id: str, since: str | None = None) -> set[str]:
        """Memory IDs used in `bank_id`, optionally only those used at/after `since`
        (ISO-8601 in the configured zone, so string comparison orders correctly)."""
        sql = "SELECT memory_id FROM study_history WHERE bank_id = ?"
        params: list[str] = [bank_id]
        if since is not None:
            sql += " AND used_at >= ?"
            params.append(since)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return {r["memory_id"] for r in rows}

    def record_study_use(self, bank_id: str, memory_ids: list[str], used_at: str) -> None:
        """Mark memory IDs as used (refreshes `used_at` if already present)."""
        if not memory_ids:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO study_history (memory_id, bank_id, used_at) "
                "VALUES (?, ?, ?)",
                [(m, bank_id, used_at) for m in memory_ids],
            )
            self._conn.commit()

    def reset_study_history(self, bank_id: str) -> int:
        """Delete all study history for a bank. Returns rows removed."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM study_history WHERE bank_id = ?", (bank_id,)
            )
            self._conn.commit()
            return cur.rowcount

    def reset_study_history_for(self, bank_id: str, memory_ids: list[str]) -> int:
        """Delete study history for only the given memory IDs in a bank.
        IDs are processed in chunks of 500. Returns rows removed."""
        ids = list(dict.fromkeys(memory_ids))
        removed = 0
        with self._lock:
            for i in range(0, len(ids), _ID_CHUNK):
                chunk = ids[i : i + _ID_CHUNK]
                marks = ",".join("?" * len(chunk))
                cur = self._conn.execute(
                    f"DELETE FROM study_history WHERE bank_id = ? "
                    f"AND memory_id IN ({marks})",
                    [bank_id, *chunk],
                )
                removed += cur.rowcount
            self._conn.commit()
        return removed

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def get_setting(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM bot_setting WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO bot_setting (key, value) VALUES (?, ?)",
                (key, value),
            )
            self._conn.commit()

    def delete_setting(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM bot_setting WHERE key = ?", (key,))
            self._conn.commit()

    def settings_with_prefix(self, prefix: str) -> list[tuple[str, str]]:
        """All (key, value) pairs whose key starts with ``prefix``, ordered by key."""
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM bot_setting WHERE key LIKE ? ESCAPE '\\' "
                "ORDER BY key",
                (escaped + "%",),
            ).fetchall()
        # LIKE is case-insensitive for ASCII; keep the match exact.
        return [(r["key"], r["value"]) for r in rows if r["key"].startswith(prefix)]

    # ------------------------------------------------------------------
    # Active quiz (single row, id = 1)
    # ------------------------------------------------------------------

    def set_active_quiz(
        self,
        quiz_message_id: int,
        question: str,
        expected_answer: str,
        sources: list[str],
        created_at: str,
    ) -> None:
        """Replace the single active quiz (clears any answered_at)."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO active_quiz "
                "(id, quiz_message_id, question, expected_answer, sources, created_at, "
                "answered_at) VALUES (1, ?, ?, ?, ?, ?, NULL)",
                (quiz_message_id, question, expected_answer, json.dumps(sources), created_at),
            )
            self._conn.commit()

    def get_active_quiz(self) -> ActiveQuiz | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM active_quiz WHERE id = 1").fetchone()
        if row is None:
            return None
        return ActiveQuiz(
            quiz_message_id=row["quiz_message_id"],
            question=row["question"],
            expected_answer=row["expected_answer"],
            sources=json.loads(row["sources"]),
            created_at=row["created_at"],
            answered_at=row["answered_at"],
        )

    def mark_quiz_answered(self, answered_at: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE active_quiz SET answered_at = ? WHERE id = 1 AND answered_at IS NULL",
                (answered_at,),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Alert state
    # ------------------------------------------------------------------

    def get_alert_state(self, check_key: str) -> AlertState | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM alert_state WHERE check_key = ?", (check_key,)
            ).fetchone()
        return _row_to_alert_state(row) if row else None

    def all_alert_states(self) -> dict[str, AlertState]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM alert_state").fetchall()
        return {r["check_key"]: _row_to_alert_state(r) for r in rows}

    def set_alert_state(
        self,
        check_key: str,
        fingerprint: str,
        is_failing: bool,
        last_sent_at: str | None,
        updated_at: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO alert_state "
                "(check_key, fingerprint, is_failing, last_sent_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (check_key, fingerprint, 1 if is_failing else 0, last_sent_at, updated_at),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Follow-up chat session (single row, id = 1)
    # ------------------------------------------------------------------

    def _delete_session_rows(self) -> None:
        """Delete the session row and all ask_turn text. Keeps ask_answer_message.
        Caller holds the lock and commits."""
        self._conn.execute("DELETE FROM ask_session")
        self._conn.execute("DELETE FROM ask_turn")

    def _purge_message_ids(self, cutoff_iso: str) -> None:
        self._conn.execute(
            "DELETE FROM ask_answer_message WHERE created_at < ?", (cutoff_iso,)
        )

    def _record_message_ids(
        self,
        session_id: str,
        message_ids: list[int],
        now_iso: str,
        bank_id: str | None = None,
        turn_seq: int | None = None,
        question_message_id: int | None = None,
    ) -> None:
        self._conn.executemany(
            "INSERT OR REPLACE INTO ask_answer_message "
            "(message_id, session_id, created_at, bank_id, turn_seq, question_message_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (m, session_id, now_iso, bank_id, turn_seq, question_message_id)
                for m in message_ids
            ],
        )

    def _trim_turns(self, session_id: str, max_turns: int) -> None:
        keep = max(max_turns, 1)
        self._conn.execute(
            "DELETE FROM ask_turn WHERE session_id = ? AND seq <= "
            "(SELECT MAX(seq) FROM ask_turn WHERE session_id = ?) - ?",
            (session_id, session_id, keep),
        )

    def open_ask_session(
        self,
        bank_id: str | None,
        question: str,
        answer: str,
        message_ids: list[int],
        now_iso: str,
        max_turns: int,
        question_message_id: int | None = None,
    ) -> AskSession:
        """Replace any session with a new one holding turn 1. Old turn text is
        deleted, old message IDs are kept (so replies to them read as ENDED)."""
        session_id = uuid.uuid4().hex
        stored = truncate_answer(answer)
        cutoff = to_local_iso(
            datetime.fromisoformat(now_iso) - timedelta(days=ASK_MESSAGE_KEEP_DAYS)
        )
        with self._lock:
            self._delete_session_rows()
            self._conn.execute(
                "INSERT INTO ask_session (id, session_id, bank_id, created_at, "
                "last_active_at) VALUES (1, ?, ?, ?, ?)",
                (session_id, bank_id, now_iso, now_iso),
            )
            self._conn.execute(
                "INSERT INTO ask_turn (session_id, seq, question, answer) "
                "VALUES (?, 1, ?, ?)",
                (session_id, question, stored),
            )
            self._trim_turns(session_id, max_turns)
            self._record_message_ids(
                session_id, message_ids, now_iso, bank_id, 1, question_message_id
            )
            self._purge_message_ids(cutoff)
            self._conn.commit()
        return AskSession(
            session_id=session_id,
            bank_id=bank_id,
            created_at=now_iso,
            last_active_at=now_iso,
        )

    def get_ask_session(self, now: datetime, idle_minutes: int) -> AskSession | None:
        """Current session, or None when absent or idle past the limit. Read-only:
        an expired session stays until `expire_ask_session` or `purge_ask_data`."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM ask_session WHERE id = 1").fetchone()
        if row is None:
            return None
        last_active = datetime.fromisoformat(row["last_active_at"])
        if not session_is_active(last_active, now, idle_minutes):
            return None
        return AskSession(
            session_id=row["session_id"],
            bank_id=row["bank_id"],
            created_at=row["created_at"],
            last_active_at=row["last_active_at"],
        )

    def expire_ask_session(
        self, now: datetime, idle_minutes: int
    ) -> ExpiredSession | None:
        """Delete an idle-expired session and its turns in one transaction.
        Returns it once; a second call returns None."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM ask_session WHERE id = 1").fetchone()
            if row is None:
                return None
            last_active = datetime.fromisoformat(row["last_active_at"])
            if session_is_active(last_active, now, idle_minutes):
                return None
            last_id = self._conn.execute(
                "SELECT MAX(message_id) FROM ask_answer_message WHERE session_id = ?",
                (row["session_id"],),
            ).fetchone()[0]
            self._delete_session_rows()
            self._conn.commit()
        return ExpiredSession(last_message_id=last_id)

    def last_answer_message_id(self, session_id: str) -> int | None:
        """Highest answer message id recorded for a session."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(message_id) FROM ask_answer_message WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return row[0]

    def get_answer_record(self, message_id: int) -> AnswerRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT message_id, session_id, bank_id, turn_seq, question_message_id "
                "FROM ask_answer_message WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        if row is None:
            return None
        return AnswerRecord(
            message_id=row["message_id"],
            session_id=row["session_id"],
            bank_id=row["bank_id"],
            turn_seq=row["turn_seq"],
            question_message_id=row["question_message_id"],
        )

    def get_turns(self, session_id: str) -> list[Turn]:
        """Turns of a session, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, question, answer FROM ask_turn WHERE session_id = ? "
                "ORDER BY seq",
                (session_id,),
            ).fetchall()
        return [Turn(seq=r["seq"], question=r["question"], answer=r["answer"]) for r in rows]

    def append_turn(
        self,
        session_id: str,
        question: str,
        answer: str,
        message_ids: list[int],
        now_iso: str,
        max_turns: int,
        question_message_id: int | None = None,
    ) -> bool:
        """Add a turn to the current session. False if `session_id` is not current."""
        stored = truncate_answer(answer)
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id, bank_id FROM ask_session WHERE id = 1"
            ).fetchone()
            if row is None or row["session_id"] != session_id:
                return False
            seq = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM ask_turn WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            self._conn.execute(
                "INSERT INTO ask_turn (session_id, seq, question, answer) "
                "VALUES (?, ?, ?, ?)",
                (session_id, seq, question, stored),
            )
            self._trim_turns(session_id, max_turns)
            self._conn.execute(
                "UPDATE ask_session SET last_active_at = ? WHERE id = 1", (now_iso,)
            )
            self._record_message_ids(
                session_id, message_ids, now_iso, row["bank_id"], seq, question_message_id
            )
            self._conn.commit()
        return True

    def set_session_bank(self, session_id: str, bank_id: str | None) -> bool:
        """Set the bank follow-ups use (None = all banks). False if `session_id` is not
        the current session. Leaves `last_active_at` and the turns unchanged."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE ask_session SET bank_id = ? WHERE id = 1 AND session_id = ?",
                (bank_id, session_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def end_ask_session(self) -> bool:
        """End the session and delete its turns. True if a session existed."""
        with self._lock:
            existed = (
                self._conn.execute("SELECT 1 FROM ask_session WHERE id = 1").fetchone()
                is not None
            )
            self._delete_session_rows()
            self._conn.commit()
        return existed

    def answer_message_state(
        self, message_id: int, now: datetime, idle_minutes: int
    ) -> AnswerState:
        """ACTIVE for an answer of the live session, ENDED for any other known
        answer message, UNKNOWN otherwise."""
        session = self.get_ask_session(now, idle_minutes)
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id FROM ask_answer_message WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        if row is None:
            return AnswerState.UNKNOWN
        if session is not None and row["session_id"] == session.session_id:
            return AnswerState.ACTIVE
        return AnswerState.ENDED

    def purge_ask_data(
        self, now: datetime, idle_minutes: int, keep_days: int = ASK_MESSAGE_KEEP_DAYS
    ) -> None:
        """Delete an expired session (with its text) and message IDs older than
        `keep_days`."""
        self.expire_ask_session(now, idle_minutes)
        cutoff = to_local_iso(now - timedelta(days=keep_days))
        with self._lock:
            self._purge_message_ids(cutoff)
            self._conn.commit()

    def count_captures_on(self, day: date) -> DayCounts:
        """Captures made on a local calendar day. captured_at is stored in the local zone,
        so the first 10 characters are the local date."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(deleted_at IS NOT NULL), 0) AS deleted "
                "FROM captured_messages WHERE substr(captured_at, 1, 10) = ?",
                (day.isoformat(),),
            ).fetchone()
        return DayCounts(captured=row["total"], deleted=row["deleted"])

    # --- personal agent (chat context + pending confirmations) ----------

    def agent_turns_recent(self, since_ts: int, limit: int) -> list[tuple[str, str, int]]:
        """Newest `limit` turns with created_at >= since_ts, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content, created_at FROM agent_turn "
                "WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
                (since_ts, max(0, limit)),
            ).fetchall()
        return [(r["role"], r["content"], r["created_at"]) for r in reversed(rows)]

    def agent_turns_add(self, rows: list[tuple[str, str, int]], keep: int) -> None:
        """Insert turns, then keep only the newest `keep` rows (one transaction)."""
        with self.transaction() as conn:
            conn.executemany(
                "INSERT INTO agent_turn (role, content, created_at) VALUES (?, ?, ?)",
                rows,
            )
            conn.execute(
                "DELETE FROM agent_turn WHERE id NOT IN "
                "(SELECT id FROM agent_turn ORDER BY id DESC LIMIT ?)",
                (max(0, keep),),
            )

    def agent_turns_clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM agent_turn")
            self._conn.commit()

    def agent_turns_after(self, after_id: int) -> list[tuple[int, str, str, int]]:
        """Rows with id > after_id as (id, role, content, created_at), oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, content, created_at FROM agent_turn WHERE id > ? ORDER BY id",
                (after_id,),
            ).fetchall()
        return [(r["id"], r["role"], r["content"], r["created_at"]) for r in rows]

    def session_summary_get(self) -> tuple[str, int, int] | None:
        """(body, folded_id, updated_at) of the single summary row, or None."""
        with self._lock:
            r = self._conn.execute(
                "SELECT body, folded_id, updated_at FROM session_summary WHERE id = 1"
            ).fetchone()
        return (r["body"], r["folded_id"], r["updated_at"]) if r else None

    def session_summary_set(self, body: str, folded_id: int, updated_at: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO session_summary (id, body, folded_id, updated_at) VALUES (1, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET body = excluded.body, "
                "folded_id = excluded.folded_id, updated_at = excluded.updated_at",
                (body, folded_id, updated_at),
            )
            self._conn.commit()

    def session_summary_delete(self, before_ts: int | None = None) -> None:
        """Delete the summary; with ``before_ts`` only when it was updated before that."""
        with self._lock:
            if before_ts is None:
                self._conn.execute("DELETE FROM session_summary")
            else:
                self._conn.execute("DELETE FROM session_summary WHERE updated_at < ?", (before_ts,))
            self._conn.commit()

    def agent_turns_purge(self, before_ts: int) -> int:
        with self._lock:
            n = self._conn.execute(
                "DELETE FROM agent_turn WHERE created_at < ?", (before_ts,)
            ).rowcount
            self._conn.commit()
        return n

    def agent_pending_add(
        self,
        token: str,
        tool: str,
        args_json: str,
        summary: str,
        now_ts: int,
        max_rows: int = 5,
    ) -> None:
        """Insert a pending action, then drop the oldest rows beyond `max_rows`."""
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO agent_pending "
                "(token, tool, args, summary, created_at) VALUES (?, ?, ?, ?, ?)",
                (token, tool, args_json, summary, now_ts),
            )
            conn.execute(
                "DELETE FROM agent_pending WHERE token NOT IN "
                "(SELECT token FROM agent_pending "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?)",
                (max(0, max_rows),),
            )

    def agent_pending_take(
        self, token: str, now_ts: int, ttl_seconds: int
    ) -> tuple[str, str, str] | None:
        """Single use: delete the row and return it unless missing or older than ttl."""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT tool, args, summary, created_at FROM agent_pending WHERE token = ?",
                (token,),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM agent_pending WHERE token = ?", (token,))
        if now_ts - row["created_at"] > ttl_seconds:
            return None
        return (row["tool"], row["args"], row["summary"])

    def agent_pending_purge(self, before_ts: int) -> int:
        with self._lock:
            n = self._conn.execute(
                "DELETE FROM agent_pending WHERE created_at < ?", (before_ts,)
            ).rowcount
            self._conn.commit()
        return n