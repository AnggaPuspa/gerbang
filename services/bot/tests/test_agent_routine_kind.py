"""Property and migration tests for the routine kind ``agent`` (personal-agent task 6.2).

Complements tests/test_agent_routine_kind_examples.py; it adds randomized coverage only.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import date, datetime, time, timezone

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from app import store as store_module
from app.routines.model import BankScope, ScheduleSpec, validate_routine
from app.routines.repo import RoutineRepo
from app.store import MigrationError, Store
from tests.test_agent_routine_kind_examples import _strip_kind

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
SPEC = ScheduleSpec("daily", "Asia/Makassar", time(7, 30))
NONE = BankScope("none")
OLD_KINDS = ["reminder", "memory", "study", "brief", "lms"]

# ------------------------------------------------------------ Property 19 (agent)


@st.composite
def st_agent_input(draw):
    name = draw(st.text(alphabet="abc xyz", min_size=0, max_size=62))
    plen = draw(st.sampled_from([0, 1, 2, 500, 999, 1000, 1001, 1100]))
    purpose = draw(st.text(alphabet="ab Ã©", min_size=plen, max_size=plen))
    if draw(st.booleans()):
        purpose = draw(st.sampled_from(["", "   ", "\n\t", " cek tugas ", "x"]))
    skind = draw(st.sampled_from(["once", "daily", "weekly"]))
    tz = draw(st.sampled_from(["Asia/Makassar", "UTC", "Not/AZone"]))
    weekdays = frozenset(draw(st.sets(st.integers(0, 6), max_size=7))) if draw(st.booleans()) else frozenset()
    sdate = date(2030, 1, 1) if draw(st.booleans()) else None
    schedule = ScheduleSpec(skind, tz, time(draw(st.integers(0, 23)), draw(st.integers(0, 59))), sdate, weekdays)
    sk = draw(st.sampled_from(["all", "list", "none"]))
    banks = tuple(draw(st.lists(st.sampled_from(["a", "b"]), max_size=2))) if sk != "all" or draw(st.booleans()) else ()
    if sk == "none" and draw(st.booleans()):
        banks = ()
    return name, schedule, purpose, BankScope(sk, banks)


def _oracle_agent_valid(name, schedule, purpose, scope) -> bool:
    if not (1 <= len(name) <= 60):
        return False
    if not (1 <= len(purpose) <= 1000) or not purpose.strip():
        return False
    if scope.kind != "none" or scope.banks:
        return False
    if schedule.tz not in ("Asia/Makassar", "UTC"):
        return False
    if schedule.kind == "weekly":
        if not schedule.weekdays:
            return False
    elif schedule.weekdays:
        return False
    if schedule.kind == "once":
        return schedule.date is not None
    return schedule.date is None


# Feature: personal-agent, Property 19: agent kind validation (extends the routine validation oracle)
@settings(max_examples=300, deadline=None)
@given(st_agent_input())
def test_property_19_agent_kind_validation(data):
    """**Validates: Requirements 14.1**"""
    name, schedule, purpose, scope = data
    problems = validate_routine(name, "agent", schedule, purpose, scope)
    assert (problems == []) == _oracle_agent_valid(name, schedule, purpose, scope)
    # The schedule rules are identical to reminder.
    same = validate_routine(name, "reminder", schedule, purpose, scope)
    assert problems == same


# ------------------------------------------------------------------- migration

_dt = st.sampled_from(["once", "daily", "weekly"])


@st.composite
def st_row(draw):
    kind = draw(st.sampled_from(OLD_KINDS))
    sched = draw(_dt)
    purpose = "" if kind in ("study", "brief", "lms") else draw(st.text(alphabet="ab Ã©æ—¥\u00a0", min_size=1, max_size=40))
    scope = "all" if kind == "memory" else "none"
    return {
        "name": draw(st.text(alphabet="abc Ã©æ—¥", min_size=1, max_size=60)),
        "kind": kind,
        "sched_kind": sched,
        "sched_tz": draw(st.sampled_from(["UTC", "Asia/Makassar"])),
        "sched_time": f"{draw(st.integers(0, 23)):02d}:{draw(st.integers(0, 59)):02d}",
        "sched_date": "2031-02-03" if sched == "once" else None,
        "sched_weekdays": draw(st.integers(1, 127)) if sched == "weekly" else 0,
        "purpose": purpose,
        "bank_scope": scope,
        "banks": "[]",
        "status": draw(st.sampled_from(["active", "paused", "done"])),
        "next_run_at": draw(st.one_of(st.none(), st.integers(1, 2**31))),
        "last_run_at": draw(st.one_of(st.none(), st.integers(1, 2**31))),
        "last_result": draw(st.sampled_from([None, "ok", "failed", "skipped", "missed"])),
        "created_at": draw(st.integers(1, 2**31)),
        "updated_at": draw(st.integers(1, 2**31)),
    }


def _fix(row):
    if row["status"] == "active" and row["next_run_at"] is None:
        row["next_run_at"] = 1
    return row


def _make_old_db(path, rows):
    s = Store(path)
    s.close()
    conn = sqlite3.connect(path)
    try:
        for r in rows:
            cols = ", ".join(r)
            marks = ", ".join("?" for _ in r)
            conn.execute(f"INSERT INTO routine ({cols}) VALUES ({marks})", list(r.values()))
        conn.commit()
    finally:
        conn.close()
    _strip_kind(path, "agent")


def _dump(path):
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT * FROM routine ORDER BY id").fetchall()
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return rows, sql, names
    finally:
        conn.close()


rows_strategy = st.lists(st_row().map(_fix), min_size=0, max_size=6)


# **Validates: Requirements 16.5**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(rows_strategy)
def test_migration_widens_once_and_preserves_rows(rows):
    """**Validates: Requirements 16.5**"""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "bot.db")
        backup = os.path.join(tmp, "bot.db.pre-agent.bak")
        _make_old_db(path, rows)
        before_rows, before_sql, _ = _dump(path)
        assert "'agent'" not in before_sql and len(before_rows) == len(rows)

        s = Store(path)
        try:
            s.close()
        finally:
            pass
        after_rows, after_sql, names = _dump(path)
        assert "'agent'" in after_sql and "routine_new" not in names
        assert after_rows == before_rows  # every row, every column, same values
        assert os.path.exists(backup)
        bak_rows, bak_sql, _ = _dump(backup)
        assert bak_rows == before_rows and "'agent'" not in bak_sql
        stamp = os.stat(backup).st_mtime_ns

        # A second open changes nothing.
        s = Store(path)
        try:
            pass
        finally:
            s.close()
        again_rows, again_sql, _ = _dump(path)
        assert (again_rows, again_sql) == (after_rows, after_sql)
        assert os.stat(backup).st_mtime_ns == stamp
        assert _dump(backup)[0] == before_rows

        # Agent rows can now be created through the repo; old rows stay.
        s = Store(path)
        try:
            repo = RoutineRepo(s)
            created = repo.create_routine("Pantau", "agent", SPEC, "cek tugas", NONE, START)
            assert created.kind == "agent"
            assert len(repo.list_routines()) == len(rows) + 1
        finally:
            s.close()
        final_rows = _dump(path)[0]
        assert final_rows[: len(rows)] == before_rows
        assert final_rows[-1][2] == "agent"


# **Validates: Requirements 16.5**
@settings(max_examples=30, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st_row().map(_fix), min_size=1, max_size=5))
def test_failed_widening_leaves_old_table_and_rows(rows):
    """**Validates: Requirements 16.5**"""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "bot.db")
        _make_old_db(path, rows)
        before = _dump(path)
        broken = store_module._ROUTINE_DDL.replace(
            "CHECK (status != 'active'", "CHECK (id < 0),\n    CHECK (status != 'active'", 1
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(store_module, "_ROUTINE_DDL", broken)
            with pytest.raises(MigrationError):
                Store(path)
        rows_after, sql_after, names = _dump(path)
        assert rows_after == before[0] and sql_after == before[1]
        assert "routine_new" not in names
        assert os.path.exists(os.path.join(tmp, "bot.db.pre-agent.bak"))
        assert _dump(os.path.join(tmp, "bot.db.pre-agent.bak"))[0] == before[0]
        # The next start with the real DDL succeeds and keeps every row.
        s = Store(path)
        try:
            assert len(RoutineRepo(s).list_routines()) == len(rows)
        finally:
            s.close()
        assert _dump(path)[0] == before[0]

