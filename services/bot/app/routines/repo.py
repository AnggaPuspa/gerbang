"""SQLite access for routines, drafts, prompts, the run log and capture retries.

Requirements 9.1, 9.2, 9.6, 9.7, 9.8, 13.7, 17.1, 17.2, 19.3.

Every write runs in `Store.transaction()`. Times are stored as UTC epoch
seconds. The next-occurrence function is injectable so this module does not
depend on `app.routines.schedule` at import time; by default it is loaded
lazily from that module.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Callable, Literal

from app.routines.model import (
    DRAFT_TTL_SECONDS,
    MAX_ROUTINES,
    PROMPT_TTL_SECONDS,
    BankScope,
    Routine,
    RoutineDraft,
    ScheduleSpec,
    validate_routine,
)
from app.store import Store

NextOccurrence = Callable[[ScheduleSpec, datetime], "datetime | None"]

# Housekeeping windows (design: Engine step 4, Requirement 13.7).
HOUSEKEEPING_TTL_SECONDS = 24 * 60 * 60
RUN_LOG_RETENTION_SECONDS = 30 * 24 * 60 * 60
DONE_ONCE_RETENTION_SECONDS = 7 * 24 * 60 * 60

_RUN_STATES = ("claimed", "sent", "failed", "skipped", "missed")
_LAST_RESULTS = ("ok", "failed", "skipped", "missed")
_UNSET = object()


class RoutineLimitError(Exception):
    """Raised when creating a routine would exceed MAX_ROUTINES (9.7)."""


class RoutineValidationError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__(",".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ClaimResult:
    routine: Routine            # routine as it was before the advance
    scheduled_at: datetime
    late_seconds: int
    state: str                  # state recorded in routine_run


@dataclass(frozen=True)
class RoutinePrompt:
    message_id: int
    target_kind: Literal["draft", "routine"]
    target_id: str
    field: str
    created_at: int

    def is_valid(self, now: datetime) -> bool:
        return _epoch(now) - self.created_at <= PROMPT_TTL_SECONDS


@dataclass(frozen=True)
class CaptureRetry:
    message_id: int
    media_kind: str
    file_id: str
    caption: str | None
    progress_message_id: int | None
    created_at: int


def _epoch(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _dt(value: int | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)


def _default_next_occurrence(spec: ScheduleSpec, after: datetime) -> datetime | None:
    from app.routines.schedule import next_occurrence

    return next_occurrence(spec, after)


def _weekdays_to_mask(days: frozenset[int]) -> int:
    mask = 0
    for d in days:
        mask |= 1 << d
    return mask


def _mask_to_weekdays(mask: int) -> frozenset[int]:
    return frozenset(d for d in range(7) if mask & (1 << d))


def _spec_to_dict(spec: ScheduleSpec) -> dict:
    return {
        "kind": spec.kind,
        "tz": spec.tz,
        "time": spec.time.strftime("%H:%M"),
        "date": spec.date.isoformat() if spec.date else None,
        "weekdays": sorted(spec.weekdays),
    }


def _spec_from_dict(d: dict) -> ScheduleSpec:
    return ScheduleSpec(
        kind=d["kind"],
        tz=d["tz"],
        time=time.fromisoformat(d["time"]),
        date=date.fromisoformat(d["date"]) if d.get("date") else None,
        weekdays=frozenset(d.get("weekdays") or ()),
    )


def _row_to_routine(row: sqlite3.Row) -> Routine:
    spec = ScheduleSpec(
        kind=row["sched_kind"],
        tz=row["sched_tz"],
        time=time.fromisoformat(row["sched_time"]),
        date=date.fromisoformat(row["sched_date"]) if row["sched_date"] else None,
        weekdays=_mask_to_weekdays(row["sched_weekdays"]),
    )
    return Routine(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        schedule=spec,
        purpose=row["purpose"],
        scope=BankScope(row["bank_scope"], tuple(json.loads(row["banks"]))),
        status=row["status"],
        next_run_at=_dt(row["next_run_at"]),
        last_run_at=_dt(row["last_run_at"]),
        last_result=row["last_result"],
    )


class RoutineRepo:
    def __init__(self, store: Store, next_occurrence: NextOccurrence | None = None) -> None:
        self._store = store
        self._next = next_occurrence or _default_next_occurrence

    def transaction(self):
        """Open a `Store.transaction()` (used by seeding)."""
        return self._store.transaction()

    # ------------------------------------------------------------------ routines

    def _insert_routine(
        self,
        conn: sqlite3.Connection,
        name: str,
        kind: str,
        schedule: ScheduleSpec,
        purpose: str,
        scope: BankScope,
        status: str,
        next_run_at: datetime | None,
        now: datetime,
    ) -> int:
        open_count = conn.execute(
            "SELECT COUNT(*) FROM routine WHERE status != 'done'"
        ).fetchone()[0]
        if open_count >= MAX_ROUTINES:
            raise RoutineLimitError()
        ts = _epoch(now)
        cur = conn.execute(
            "INSERT INTO routine (name, kind, sched_kind, sched_tz, sched_time, sched_date,"
            " sched_weekdays, purpose, bank_scope, banks, status, next_run_at,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                name,
                kind,
                schedule.kind,
                schedule.tz,
                schedule.time.strftime("%H:%M"),
                schedule.date.isoformat() if schedule.date else None,
                _weekdays_to_mask(schedule.weekdays),
                purpose,
                scope.kind,
                json.dumps(list(scope.banks)),
                status,
                _epoch(next_run_at) if next_run_at else None,
                ts,
                ts,
            ),
        )
        return int(cur.lastrowid)

    def create_routine(
        self,
        name: str,
        kind: str,
        schedule: ScheduleSpec,
        purpose: str,
        scope: BankScope,
        now: datetime,
        *,
        status: Literal["active", "paused"] = "active",
        conn: sqlite3.Connection | None = None,
    ) -> Routine:
        """Create a routine. Pass `conn` to join an open `Store.transaction()`
        (used by seeding). Raises RoutineValidationError or RoutineLimitError."""
        problems = validate_routine(name, kind, schedule, purpose, scope)
        next_run: datetime | None = None
        if status == "active":
            next_run = self._next(schedule, now)
            if next_run is None:
                problems.append("date")
        if problems:
            raise RoutineValidationError(list(dict.fromkeys(problems)))
        if conn is not None:
            rid = self._insert_routine(
                conn, name, kind, schedule, purpose, scope, status, next_run, now
            )
            return self._get(conn, rid)  # type: ignore[return-value]
        with self._store.transaction() as c:
            rid = self._insert_routine(c, name, kind, schedule, purpose, scope, status, next_run, now)
            return self._get(c, rid)  # type: ignore[return-value]

    @staticmethod
    def _get(conn: sqlite3.Connection, routine_id: int) -> Routine | None:
        row = conn.execute("SELECT * FROM routine WHERE id = ?", (routine_id,)).fetchone()
        return _row_to_routine(row) if row else None

    def get_routine(self, routine_id: int) -> Routine | None:
        with self._store.transaction() as c:
            return self._get(c, routine_id)

    def list_routines(self) -> list[Routine]:
        """Active by next occurrence, then paused, then done (11.1)."""
        with self._store.transaction() as c:
            rows = c.execute(
                "SELECT * FROM routine ORDER BY"
                " CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END,"
                " COALESCE(next_run_at, 9223372036854775807), id"
            ).fetchall()
        return [_row_to_routine(r) for r in rows]

    def count_open(self) -> int:
        with self._store.transaction() as c:
            return int(
                c.execute("SELECT COUNT(*) FROM routine WHERE status != 'done'").fetchone()[0]
            )

    def update_routine(
        self,
        routine_id: int,
        now: datetime,
        *,
        name: str | object = _UNSET,
        schedule: ScheduleSpec | object = _UNSET,
        purpose: str | object = _UNSET,
        scope: BankScope | object = _UNSET,
        status: str | object = _UNSET,
        next_run_at: datetime | None | object = _UNSET,
    ) -> Routine | None:
        """Apply the given fields; returns None if the routine does not exist.
        Invalid combined values raise RoutineValidationError and change nothing."""
        with self._store.transaction() as c:
            cur = self._get(c, routine_id)
            if cur is None:
                return None
            new_name = cur.name if name is _UNSET else name
            new_sched = cur.schedule if schedule is _UNSET else schedule
            new_purpose = cur.purpose if purpose is _UNSET else purpose
            new_scope = cur.scope if scope is _UNSET else scope
            new_status = cur.status if status is _UNSET else status
            new_next = cur.next_run_at if next_run_at is _UNSET else next_run_at
            problems = validate_routine(new_name, cur.kind, new_sched, new_purpose, new_scope)
            if new_status == "active" and new_next is None:
                problems.append("next_run_at")
            if new_status not in ("active", "paused", "done"):
                problems.append("status")
            if problems:
                raise RoutineValidationError(list(dict.fromkeys(problems)))
            c.execute(
                "UPDATE routine SET name=?, sched_kind=?, sched_tz=?, sched_time=?, sched_date=?,"
                " sched_weekdays=?, purpose=?, bank_scope=?, banks=?, status=?, next_run_at=?,"
                " updated_at=? WHERE id=?",
                (
                    new_name,
                    new_sched.kind,
                    new_sched.tz,
                    new_sched.time.strftime("%H:%M"),
                    new_sched.date.isoformat() if new_sched.date else None,
                    _weekdays_to_mask(new_sched.weekdays),
                    new_purpose,
                    new_scope.kind,
                    json.dumps(list(new_scope.banks)),
                    new_status,
                    _epoch(new_next) if new_next else None,
                    _epoch(now),
                    routine_id,
                ),
            )
            return self._get(c, routine_id)

    def delete_routine(self, routine_id: int) -> bool:
        with self._store.transaction() as c:
            cur = c.execute("DELETE FROM routine WHERE id = ?", (routine_id,))
            return cur.rowcount > 0

    def pause_routine(self, routine_id: int, now: datetime) -> Routine | None:
        """Pause: next_run_at becomes NULL (14.1)."""
        with self._store.transaction() as c:
            cur = self._get(c, routine_id)
            if cur is None:
                return None
            if cur.status == "active":
                c.execute(
                    "UPDATE routine SET status='paused', next_run_at=NULL, updated_at=? WHERE id=?",
                    (_epoch(now), routine_id),
                )
            return self._get(c, routine_id)

    def resume_routine(self, routine_id: int, now: datetime) -> Routine | None:
        """Resume: next_run_at = next occurrence after `now` (14.2). Returns
        None if missing, or the unchanged routine if it cannot be resumed
        (an elapsed once-routine); check `.status` to tell."""
        with self._store.transaction() as c:
            cur = self._get(c, routine_id)
            if cur is None:
                return None
            if cur.status != "paused":
                return cur
            nxt = self._next(cur.schedule, now)
            if nxt is None:
                return cur
            c.execute(
                "UPDATE routine SET status='active', next_run_at=?, updated_at=? WHERE id=?",
                (_epoch(nxt), _epoch(now), routine_id),
            )
            return self._get(c, routine_id)

    # ------------------------------------------------------------- due and claim

    def due_routines(self, now: datetime) -> list[Routine]:
        """Active routines with next_run_at <= now, oldest first."""
        with self._store.transaction() as c:
            rows = c.execute(
                "SELECT * FROM routine WHERE status='active' AND next_run_at IS NOT NULL"
                " AND next_run_at <= ? ORDER BY next_run_at, id",
                (_epoch(now),),
            ).fetchall()
        return [_row_to_routine(r) for r in rows]

    def claim_occurrence(
        self,
        routine_id: int,
        expected_next_run_at: datetime,
        now: datetime,
        *,
        state: Literal["claimed", "skipped", "missed"] = "claimed",
    ) -> ClaimResult | None:
        """Claim one occurrence in a single transaction.

        Re-reads the row and requires status 'active' and next_run_at equal to
        `expected_next_run_at`; inserts into routine_run with OR IGNORE (stops
        if no row was inserted); then advances next_run_at to the first
        occurrence after max(now, scheduled), or marks a once-routine done.
        Returns None when the claim is lost."""
        if state not in ("claimed", "skipped", "missed"):
            raise ValueError("state")
        scheduled = _epoch(expected_next_run_at)
        now_ts = _epoch(now)
        with self._store.transaction() as c:
            row = c.execute("SELECT * FROM routine WHERE id = ?", (routine_id,)).fetchone()
            if row is None or row["status"] != "active" or row["next_run_at"] != scheduled:
                return None
            routine = _row_to_routine(row)
            late = max(0, now_ts - scheduled)
            finished = None if state == "claimed" else now_ts
            cur = c.execute(
                "INSERT OR IGNORE INTO routine_run"
                " (routine_id, scheduled_at, state, late_seconds, claimed_at, finished_at)"
                " VALUES (?,?,?,?,?,?)",
                (routine_id, scheduled, state, late, now_ts, finished),
            )
            if cur.rowcount == 0:
                return None
            nxt = None
            if routine.schedule.kind != "once":
                nxt = self._next(routine.schedule, max(now, expected_next_run_at))
            last_result = None if state == "claimed" else state
            if nxt is None:
                c.execute(
                    "UPDATE routine SET status='done', next_run_at=NULL, updated_at=?,"
                    " last_run_at=COALESCE(?, last_run_at), last_result=COALESCE(?, last_result)"
                    " WHERE id=?",
                    (now_ts, now_ts if last_result else None, last_result, routine_id),
                )
            else:
                c.execute(
                    "UPDATE routine SET next_run_at=?, updated_at=?,"
                    " last_run_at=COALESCE(?, last_run_at), last_result=COALESCE(?, last_result)"
                    " WHERE id=?",
                    (_epoch(nxt), now_ts, now_ts if last_result else None, last_result, routine_id),
                )
            return ClaimResult(routine, _dt(scheduled), late, state)  # type: ignore[arg-type]

    def finish_run(
        self,
        routine_id: int,
        scheduled_at: datetime,
        state: Literal["sent", "failed", "skipped", "missed"],
        now: datetime,
        detail: str | None = None,
    ) -> None:
        """Record the outcome of a claimed run and update the routine's last_*."""
        if state not in _RUN_STATES[1:]:
            raise ValueError("state")
        result = {"sent": "ok", "failed": "failed", "skipped": "skipped", "missed": "missed"}[state]
        with self._store.transaction() as c:
            c.execute(
                "UPDATE routine_run SET state=?, finished_at=?, detail=?"
                " WHERE routine_id=? AND scheduled_at=?",
                (state, _epoch(now), detail, routine_id, _epoch(scheduled_at)),
            )
            c.execute(
                "UPDATE routine SET last_run_at=?, last_result=? WHERE id=?",
                (_epoch(now), result, routine_id),
            )

    def get_run_state(self, routine_id: int, scheduled_at: datetime) -> str | None:
        with self._store.transaction() as c:
            row = c.execute(
                "SELECT state FROM routine_run WHERE routine_id=? AND scheduled_at=?",
                (routine_id, _epoch(scheduled_at)),
            ).fetchone()
        return row["state"] if row else None

    def mark_interrupted_runs(self, now: datetime) -> int:
        """Runs left 'claimed' by a previous process become failed/interrupted."""
        with self._store.transaction() as c:
            cur = c.execute(
                "UPDATE routine_run SET state='failed', detail='interrupted', finished_at=?"
                " WHERE state='claimed'",
                (_epoch(now),),
            )
            return cur.rowcount

    # -------------------------------------------------------------------- drafts

    def create_draft(
        self,
        name: str,
        kind: str,
        schedule: ScheduleSpec,
        purpose: str,
        scope: BankScope,
        now: datetime,
        card_message_id: int | None = None,
    ) -> RoutineDraft:
        draft_id = uuid.uuid4().hex[:8]
        payload = json.dumps(
            {
                "name": name,
                "kind": kind,
                "schedule": _spec_to_dict(schedule),
                "purpose": purpose,
                "scope": {"kind": scope.kind, "banks": list(scope.banks)},
            }
        )
        ts = _epoch(now)
        with self._store.transaction() as c:
            c.execute(
                "INSERT INTO routine_draft (id, payload, card_message_id, state, created_at,"
                " updated_at) VALUES (?,?,?,?,?,?)",
                (draft_id, payload, card_message_id, "open", ts, ts),
            )
        return RoutineDraft(
            id=draft_id, name=name, kind=kind, schedule=schedule, purpose=purpose,
            scope=scope, state="open", card_message_id=card_message_id,
            created_at=ts, updated_at=ts,
        )  # type: ignore[arg-type]

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> RoutineDraft:
        p = json.loads(row["payload"])
        return RoutineDraft(
            id=row["id"],
            name=p["name"],
            kind=p["kind"],
            schedule=_spec_from_dict(p["schedule"]),
            purpose=p["purpose"],
            scope=BankScope(p["scope"]["kind"], tuple(p["scope"]["banks"])),
            state=row["state"],
            card_message_id=row["card_message_id"],
            routine_id=row["routine_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_draft(self, draft_id: str, now: datetime | None = None) -> RoutineDraft | None:
        """Return the draft, or None if missing or (when `now` is given) older
        than 60 minutes since its last update (11.6)."""
        with self._store.transaction() as c:
            row = c.execute("SELECT * FROM routine_draft WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            return None
        if now is not None and _epoch(now) - row["updated_at"] > DRAFT_TTL_SECONDS:
            return None
        return self._row_to_draft(row)

    def update_draft(
        self,
        draft_id: str,
        now: datetime,
        *,
        name: str | object = _UNSET,
        schedule: ScheduleSpec | object = _UNSET,
        purpose: str | object = _UNSET,
        scope: BankScope | object = _UNSET,
        card_message_id: int | None | object = _UNSET,
    ) -> RoutineDraft | None:
        """Update an open, unexpired draft; None otherwise."""
        with self._store.transaction() as c:
            row = c.execute("SELECT * FROM routine_draft WHERE id = ?", (draft_id,)).fetchone()
            if (
                row is None
                or row["state"] != "open"
                or _epoch(now) - row["updated_at"] > DRAFT_TTL_SECONDS
            ):
                return None
            d = self._row_to_draft(row)
            payload = json.dumps(
                {
                    "name": d.name if name is _UNSET else name,
                    "kind": d.kind,
                    "schedule": _spec_to_dict(d.schedule if schedule is _UNSET else schedule),
                    "purpose": d.purpose if purpose is _UNSET else purpose,
                    "scope": {
                        "kind": (d.scope if scope is _UNSET else scope).kind,
                        "banks": list((d.scope if scope is _UNSET else scope).banks),
                    },
                }
            )
            card = d.card_message_id if card_message_id is _UNSET else card_message_id
            c.execute(
                "UPDATE routine_draft SET payload=?, card_message_id=?, updated_at=? WHERE id=?",
                (payload, card, _epoch(now), draft_id),
            )
            row = c.execute("SELECT * FROM routine_draft WHERE id = ?", (draft_id,)).fetchone()
            return self._row_to_draft(row)

    def cancel_draft(self, draft_id: str, now: datetime) -> bool:
        with self._store.transaction() as c:
            cur = c.execute(
                "UPDATE routine_draft SET state='cancelled', updated_at=?"
                " WHERE id=? AND state='open'",
                (_epoch(now), draft_id),
            )
            return cur.rowcount > 0

    def save_draft(self, draft_id: str, now: datetime) -> tuple[Routine, bool] | None:
        """Turn an open draft into a routine exactly once (11.3, 11.7).

        Returns (routine, True) when created, (routine, False) when the draft
        was already saved, and None when the draft is missing, cancelled or
        expired. Raises RoutineLimitError or RoutineValidationError (the draft
        stays open)."""
        with self._store.transaction() as c:
            row = c.execute("SELECT * FROM routine_draft WHERE id = ?", (draft_id,)).fetchone()
            if row is None:
                return None
            if row["state"] == "saved":
                existing = self._get(c, row["routine_id"]) if row["routine_id"] else None
                return (existing, False) if existing else None
            if row["state"] != "open" or _epoch(now) - row["updated_at"] > DRAFT_TTL_SECONDS:
                return None
            d = self._row_to_draft(row)
            problems = validate_routine(d.name, d.kind, d.schedule, d.purpose, d.scope)
            nxt = self._next(d.schedule, now)
            if nxt is None:
                problems.append("date")
            if problems:
                raise RoutineValidationError(list(dict.fromkeys(problems)))
            rid = self._insert_routine(
                c, d.name, d.kind, d.schedule, d.purpose, d.scope, "active", nxt, now
            )
            c.execute(
                "UPDATE routine_draft SET state='saved', routine_id=?, updated_at=? WHERE id=?",
                (rid, _epoch(now), draft_id),
            )
            return (self._get(c, rid), True)  # type: ignore[return-value]

    # ------------------------------------------------------------------- prompts

    def put_prompt(
        self,
        message_id: int,
        target_kind: Literal["draft", "routine"],
        target_id: str,
        field: str,
        now: datetime,
    ) -> None:
        with self._store.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO routine_prompt"
                " (message_id, target_kind, target_id, field, created_at) VALUES (?,?,?,?,?)",
                (message_id, target_kind, str(target_id), field, _epoch(now)),
            )

    def get_prompt(self, message_id: int) -> RoutinePrompt | None:
        """Return the prompt even when past its 60 minutes so the handler can
        say it expired; check `is_valid(now)`."""
        with self._store.transaction() as c:
            row = c.execute(
                "SELECT * FROM routine_prompt WHERE message_id = ?", (message_id,)
            ).fetchone()
        if row is None:
            return None
        return RoutinePrompt(
            row["message_id"], row["target_kind"], row["target_id"], row["field"],
            row["created_at"],
        )

    def delete_prompt(self, message_id: int) -> None:
        with self._store.transaction() as c:
            c.execute("DELETE FROM routine_prompt WHERE message_id = ?", (message_id,))

    # ------------------------------------------------------------ capture retries

    def put_capture_retry(
        self,
        message_id: int,
        media_kind: str,
        file_id: str,
        caption: str | None,
        progress_message_id: int | None,
        now: datetime,
    ) -> None:
        with self._store.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO capture_retry (message_id, media_kind, file_id,"
                " caption, progress_message_id, created_at) VALUES (?,?,?,?,?,?)",
                (message_id, media_kind, file_id, caption, progress_message_id, _epoch(now)),
            )

    def get_capture_retry(self, message_id: int) -> CaptureRetry | None:
        with self._store.transaction() as c:
            row = c.execute(
                "SELECT * FROM capture_retry WHERE message_id = ?", (message_id,)
            ).fetchone()
        if row is None:
            return None
        return CaptureRetry(
            row["message_id"], row["media_kind"], row["file_id"], row["caption"],
            row["progress_message_id"], row["created_at"],
        )

    def delete_capture_retry(self, message_id: int) -> None:
        with self._store.transaction() as c:
            c.execute("DELETE FROM capture_retry WHERE message_id = ?", (message_id,))

    # ------------------------------------------------------------- housekeeping

    def purge_housekeeping(self, now: datetime) -> dict[str, int]:
        """Purge drafts, prompts and capture retries older than 24 hours,
        run-log rows older than 30 days, and `done` routines 7 days after
        their last run (Requirement 13.7). Returns row counts per table."""
        ts = _epoch(now)
        with self._store.transaction() as c:
            drafts = c.execute(
                "DELETE FROM routine_draft WHERE updated_at < ?",
                (ts - HOUSEKEEPING_TTL_SECONDS,),
            ).rowcount
            prompts = c.execute(
                "DELETE FROM routine_prompt WHERE created_at < ?",
                (ts - HOUSEKEEPING_TTL_SECONDS,),
            ).rowcount
            retries = c.execute(
                "DELETE FROM capture_retry WHERE created_at < ?",
                (ts - HOUSEKEEPING_TTL_SECONDS,),
            ).rowcount
            runs = c.execute(
                "DELETE FROM routine_run WHERE claimed_at < ?",
                (ts - RUN_LOG_RETENTION_SECONDS,),
            ).rowcount
            done = c.execute(
                "DELETE FROM routine WHERE status='done'"
                " AND COALESCE(last_run_at, updated_at) < ?",
                (ts - DONE_ONCE_RETENTION_SECONDS,),
            ).rowcount
        return {
            "drafts": drafts,
            "prompts": prompts,
            "capture_retries": retries,
            "runs": runs,
            "done_routines": done,
        }
