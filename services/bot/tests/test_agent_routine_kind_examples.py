"""Routine kind ``agent``: model, bot.db widening, repo and UI (personal-agent task 6.1)."""
import sqlite3
from datetime import datetime, time, timedelta, timezone

import pytest

from app import store as store_module
from app.routines import ui
from app.routines.model import RoutineKind, ScheduleSpec, BankScope, validate_routine
from app.routines.repo import RoutineRepo, RoutineValidationError
from app.store import MigrationError, Store

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
SPEC = ScheduleSpec("daily", "Asia/Makassar", time(7, 30))
NONE = BankScope("none")


def _strip_kind(path, kind):
    """Rewrite the stored routine DDL as if `kind` had never been allowed."""
    conn = sqlite3.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
    assert f",'{kind}'" in sql
    conn.execute("PRAGMA writable_schema=ON")
    conn.execute(
        "UPDATE sqlite_master SET sql=? WHERE name='routine'",
        (sql.replace(f",'{kind}'", ""),),
    )
    conn.execute("PRAGMA writable_schema=OFF")
    conn.commit()
    conn.close()


def _insert_agent(path):
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO routine (name, kind, sched_kind, sched_tz, sched_time, bank_scope,"
            " status, next_run_at, created_at, updated_at, purpose)"
            " VALUES ('x','agent','daily','UTC','07:30','none','active',1,1,1,'p')"
        )
    finally:
        conn.close()


def _old_db(tmp_path, *, strip_lms=False):
    path = tmp_path / "bot.db"
    s = Store(str(path))
    repo = RoutineRepo(s)
    r1 = repo.create_routine("Brief", "brief", SPEC, "", NONE, START)
    r2 = repo.create_routine("Ingat", "reminder", SPEC, "minum", NONE, START, status="paused")
    r3 = repo.create_routine("Digest", "lms", SPEC, "", NONE, START)
    s.close()
    _strip_kind(path, "agent")
    if strip_lms:
        _strip_kind(path, "lms")
    return path, (r1, r2, r3)


# --------------------------------------------------------------------- model


def test_kind_enum_value():
    assert RoutineKind.AGENT.value == "agent"


def test_validate_agent_like_reminder():
    assert validate_routine("Pantau", "agent", SPEC, "cek tugas", NONE) == []
    assert validate_routine("Pantau", "agent", SPEC, "a" * 1000, NONE) == []
    assert "purpose" in validate_routine("Pantau", "agent", SPEC, "", NONE)
    assert "purpose" in validate_routine("Pantau", "agent", SPEC, "   ", NONE)
    assert "purpose" in validate_routine("Pantau", "agent", SPEC, "a" * 1001, NONE)
    assert "scope" in validate_routine("Pantau", "agent", SPEC, "x", BankScope("all"))
    assert "scope" in validate_routine("Pantau", "agent", SPEC, "x", BankScope("list", ("a",)))
    once = ScheduleSpec("once", "Asia/Makassar", time(7, 30))
    assert "date" in validate_routine("Pantau", "agent", once, "x", NONE)
    assert "name" in validate_routine("", "agent", SPEC, "x", NONE)
    assert "kind" in validate_routine("n", "bogus", SPEC, "x", NONE)


# ------------------------------------------------------------------- storage


def test_fresh_db_accepts_agent(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    r = RoutineRepo(s).create_routine("Pantau", "agent", SPEC, "cek", NONE, START)
    assert r.kind == "agent"
    s.close()
    assert not (tmp_path / "bot.db.pre-agent.bak").exists()
    assert not (tmp_path / "bot.db.pre-lms.bak").exists()


def test_widening_runs_once_and_keeps_rows(tmp_path):
    path, (r1, r2, r3) = _old_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_agent(path)
    s = Store(str(path))
    repo = RoutineRepo(s)
    assert sorted(r.name for r in repo.list_routines()) == ["Brief", "Digest", "Ingat"]
    assert repo.get_routine(r2.id).status == "paused"
    assert repo.get_routine(r3.id).kind == "lms"
    repo.create_routine("Pantau", "agent", SPEC, "cek", NONE, START)
    assert (tmp_path / "bot.db.pre-agent.bak").exists()
    assert not (tmp_path / "bot.db.pre-lms.bak").exists()
    assert s._conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert s._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    idx = [r[0] for r in s._conn.execute("SELECT name FROM sqlite_master WHERE type='index'")]
    assert "idx_routine_due" in idx
    sql = s._conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
    assert "'lms'" in sql and "'agent'" in sql
    s.close()


def test_second_open_is_a_no_op(tmp_path):
    path, _ = _old_db(tmp_path)
    Store(str(path)).close()
    backup = tmp_path / "bot.db.pre-agent.bak"
    stamp = backup.stat().st_mtime_ns
    s = Store(str(path))
    sql_before = s._conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
    s.close()
    s = Store(str(path))
    assert s._conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0] == sql_before
    assert len(RoutineRepo(s).list_routines()) == 3
    s.close()
    assert backup.stat().st_mtime_ns == stamp


def test_db_without_lms_and_agent_gets_both(tmp_path):
    path, _ = _old_db(tmp_path, strip_lms=True)
    s = Store(str(path))
    repo = RoutineRepo(s)
    repo.create_routine("Pantau", "agent", SPEC, "cek", NONE, START)
    assert len(repo.list_routines()) == 4
    s.close()
    assert (tmp_path / "bot.db.pre-agent.bak").exists()
    assert (tmp_path / "bot.db.pre-lms.bak").exists()


def test_backup_holds_pre_widening_data(tmp_path):
    path, _ = _old_db(tmp_path)
    Store(str(path)).close()
    conn = sqlite3.connect(tmp_path / "bot.db.pre-agent.bak")
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
    count = conn.execute("SELECT COUNT(*) FROM routine").fetchone()[0]
    conn.close()
    assert "'agent'" not in sql and count == 3


def test_failure_rolls_back_and_raises(tmp_path, monkeypatch):
    path, _ = _old_db(tmp_path)
    # The rebuilt table rejects every copied row, so the INSERT .. SELECT fails mid-transaction.
    broken = store_module._ROUTINE_DDL.replace(
        "CHECK (status != 'active'", "CHECK (id < 0),\n    CHECK (status != 'active'", 1
    )
    monkeypatch.setattr(store_module, "_ROUTINE_DDL", broken)
    with pytest.raises(MigrationError):
        Store(str(path))
    assert (tmp_path / "bot.db.pre-agent.bak").exists()
    conn = sqlite3.connect(path)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
    count = conn.execute("SELECT COUNT(*) FROM routine").fetchone()[0]
    conn.close()
    assert "routine_new" not in names
    assert "'agent'" not in sql and count == 3
    # With the real DDL the next start succeeds.
    monkeypatch.undo()
    s = Store(str(path))
    assert len(RoutineRepo(s).list_routines()) == 3
    s.close()


# ---------------------------------------------------------------------- repo


def test_repo_lifecycle(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    try:
        repo = RoutineRepo(s)
        r = repo.create_routine("Pantau", "agent", SPEC, "cek tugas lms", NONE, START)
        assert r.kind == "agent" and r.purpose == "cek tugas lms" and r.status == "active"
        assert [x.id for x in repo.list_routines()] == [r.id]
        new_spec = ScheduleSpec("daily", "Asia/Makassar", time(9, 0))
        u = repo.update_routine(r.id, START, name="Pantau 2", purpose="cek jadwal", schedule=new_spec)
        assert u is not None and (u.name, u.purpose, u.schedule.time) == ("Pantau 2", "cek jadwal", time(9, 0))
        with pytest.raises(RoutineValidationError):  # invalid keeps the old value
            repo.update_routine(r.id, START, purpose="")
        assert repo.get_routine(r.id).purpose == "cek jadwal"
        paused = repo.pause_routine(r.id, START)
        assert paused.status == "paused"
        resumed = repo.resume_routine(r.id, START)
        assert resumed.status == "active" and resumed.next_run_at is not None
        assert repo.delete_routine(r.id)
        assert repo.get_routine(r.id) is None
    finally:
        s.close()


# ------------------------------------------------------------------------ UI


def _agent(repo, status="active"):
    return repo.create_routine("Pantau", "agent", SPEC, "cek tugas <lms>", NONE, START, status=status)


def test_edit_menu_fields(tmp_path):
    assert ui.edit_fields_for("agent") == ["j", "p", "n"]
    s = Store(str(tmp_path / "bot.db"))
    try:
        r = _agent(RoutineRepo(s))
        text, rows = ui.render_edit_menu(r)
        labels = [b[0] for row in rows for b in row]
        assert labels[:3] == ["Jadwal", "Prompt", "Nama"]
        assert not any("Bank" in lbl for lbl in labels)
        assert "Pantau" in text
        assert "Prompt" in ui.render_edit_prompt(r, "p", START)
    finally:
        s.close()


def test_card_list_and_labels(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    try:
        repo = RoutineRepo(s)
        r = _agent(repo)
        now = START - timedelta(hours=1)
        text, rows = ui.render_routine_card(r, now)
        assert "cek tugas &lt;lms&gt;" in text and "<lms>" not in text
        assert "Agent" in text and "Bank:" not in text
        assert len(text.splitlines()) <= ui.CARD_MAX_LINES
        data = [d for row in rows for _, d in row]
        assert ui.cb_pause(r.id) in data and ui.cb_run(r.id) in data
        assert ui.cb_edit_menu(r.id) in data and ui.cb_delete(r.id) in data
        paused = repo.pause_routine(r.id, START)
        _, rows = ui.render_routine_card(paused, now)
        assert ui.cb_activate(r.id) in [d for row in rows for _, d in row]
        list_text, list_rows = ui.render_list([paused], now)
        assert "Pantau" in list_text
        assert ui.list_button_label(paused) == "⏸️ Pantau"
        confirm, _ = ui.render_delete_confirm(paused)
        assert "Pantau" in confirm
        # Other kinds keep their card unchanged.
        other = repo.create_routine("Ingat", "reminder", SPEC, "minum", NONE, START)
        assert "Bank:" in ui.render_routine_card(other, now)[0]
        assert ui.edit_fields_for("lms") == ["j", "n"]
    finally:
        s.close()
