"""Unit tests for bridge.db queries, health parsing and the alert state machine
(Req 10.3-10.9)."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.memory.hindsight import Operation
from app.monitor.alerts import fingerprint, process_results
from app.monitor.bridge import read_bridge, sanitize_error
from app.monitor.health import (
    CheckResult,
    check_bridge_report,
    is_stuck,
    parse_timestamp,
)
from app.store import Store

NOW_EPOCH = 1_800_000_000.0

SCHEMA = """
CREATE TABLE files (
    rel_path TEXT PRIMARY KEY, bank_id TEXT, document_id TEXT, status TEXT,
    size INTEGER, mtime_ns INTEGER, sha256 TEXT, attempts INTEGER DEFAULT 0,
    last_error TEXT, not_before REAL, queued_at REAL, synced_at REAL, updated_at REAL
)
"""


def make_bridge(path, rows):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(SCHEMA)
    for r in rows:
        conn.execute(
            "INSERT INTO files (rel_path, bank_id, document_id, status, attempts, "
            "last_error, queued_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (r["p"], r["bank"], f"drive:{r['p']}", r["status"], r.get("attempts", 0),
             r.get("err"), r.get("queued"), r.get("updated")),
        )
    conn.commit()
    conn.close()


# ---------------- bridge.py ----------------

def test_bridge_counts_failed_and_stuck(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(db, [
        {"p": "notes/a.md", "bank": "notes", "status": "synced"},
        {"p": "notes/b.md", "bank": "notes", "status": "pending",
         "queued": NOW_EPOCH - 3600},   # stuck (60 min > 30)
        {"p": "notes/c.md", "bank": "notes", "status": "pending",
         "queued": NOW_EPOCH - 60},     # fresh
        {"p": "tugas/d.md", "bank": "courses", "status": "error", "attempts": 3,
         "err": "boom token=abc123"},
        {"p": "tugas/e.md", "bank": "courses", "status": "pending",
         "queued": None, "updated": NOW_EPOCH - 7200},  # fallback to updated_at
        {"p": "other/f.md", "bank": "other", "status": "error"},  # ignored bank
    ])
    rep = read_bridge(str(db), 30, now=NOW_EPOCH)
    assert rep.readable
    assert rep.count("notes", "synced") == 1
    assert rep.count("notes", "pending") == 2
    assert rep.count("courses", "error") == 1
    assert rep.failed_total == 1 and rep.pending_total == 3
    assert {p.rel_path for p in rep.stuck} == {"notes/b.md", "tugas/e.md"}
    (failed,) = rep.failed
    assert failed.attempts == 3 and "abc123" not in failed.last_error


def test_bridge_unreadable_reports_error(tmp_path):
    rep = read_bridge(str(tmp_path / "missing.db"), 30, now=NOW_EPOCH)
    assert not rep.readable and rep.error
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database" * 100)
    assert not read_bridge(str(junk), 30, now=NOW_EPOCH).readable


def test_bridge_is_read_only(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(db, [{"p": "x.md", "bank": "notes", "status": "synced"}])
    from app.monitor.bridge import open_readonly

    conn = open_readonly(str(db))
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM files")
    conn.close()


def test_sanitize_error_truncates_and_redacts():
    out = sanitize_error("x " * 300 + "sk-abcdefgh12345")
    assert len(out) <= 200
    assert "sk-abcdefgh" not in sanitize_error("fail sk-abcdefgh12345")
    assert sanitize_error(None) == ""


# ---------------- health.py ----------------

def test_parse_timestamp_variants():
    z = parse_timestamp("2025-01-01T10:00:00Z")
    off = parse_timestamp("2025-01-01T18:00:00+08:00")
    naive = parse_timestamp("2025-01-01T10:00:00")
    assert z == off == naive
    assert z.tzinfo is not None
    assert parse_timestamp("garbage") is None
    assert parse_timestamp(None) is None


def test_is_stuck():
    now = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    old = "2025-01-01T11:00:00Z"
    new = "2025-01-01T11:50:00Z"
    assert is_stuck(Operation("1", "pending", created_at=old), 30, now)
    assert is_stuck(Operation("1", "processing", updated_at=old), 30, now)
    assert not is_stuck(Operation("1", "pending", created_at=new), 30, now)
    assert not is_stuck(Operation("1", "completed", created_at=old), 30, now)
    assert not is_stuck(Operation("1", "pending"), 30, now)


def test_check_bridge_report(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(db, [
        {"p": "t/d.md", "bank": "courses", "status": "error"},
        {"p": "n/a.md", "bank": "notes", "status": "synced"},
    ])
    results = {r.check_key: r for r in check_bridge_report(read_bridge(str(db), 30, now=NOW_EPOCH))}
    assert not results["bridge:courses"].ok
    assert results["bridge:courses"].items == ("courses:error:t/d.md",)
    assert results["bridge:notes"].ok
    bad = check_bridge_report(read_bridge(str(tmp_path / "nope.db"), 30))
    assert [r.check_key for r in bad] == ["bridge_db"] and not bad[0].ok


# ---------------- alerts.py ----------------

T0 = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)


def fail(key="bridge:notes", items=("a",)):
    return CheckResult(key, False, f"{key} gagal", tuple(items))


def ok(key="bridge:notes"):
    return CheckResult(key, True)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    yield s
    s.close()


class Sender:
    def __init__(self, fail_times=0):
        self.sent: list[str] = []
        self.fail_times = fail_times

    async def __call__(self, text):
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("telegram down")
        self.sent.append(text)


def run(store, results, sender, now, cooldown=60):
    return asyncio.run(
        process_results(store, results, sender, cooldown_minutes=cooldown, now=now)
    )


def test_fingerprint_order_independent():
    assert fingerprint(fail(items=("a", "b"))) == fingerprint(fail(items=("b", "a", "a")))
    assert fingerprint(fail(items=("a",))) != fingerprint(fail(items=("b",)))


def test_healthy_is_silent(store):
    s = Sender()
    plan = run(store, [ok(), ok("hindsight_health")], s, T0)
    assert s.sent == [] and plan.alert is None and plan.recovery is None
    assert store.all_alert_states() == {}


def test_new_failure_alerts_once(store):
    s = Sender()
    run(store, [fail()], s, T0)
    assert len(s.sent) == 1
    st = store.get_alert_state("bridge:notes")
    assert st.is_failing and st.fingerprint == fingerprint(fail())


def test_repeat_within_cooldown_suppressed_then_resent_after(store):
    s = Sender()
    run(store, [fail()], s, T0)
    run(store, [fail()], s, T0 + timedelta(minutes=30))
    assert len(s.sent) == 1
    run(store, [fail()], s, T0 + timedelta(minutes=61))
    assert len(s.sent) == 2


def test_changed_fingerprint_alerts_immediately(store):
    s = Sender()
    run(store, [fail(items=("a",))], s, T0)
    run(store, [fail(items=("a", "b"))], s, T0 + timedelta(minutes=1))
    assert len(s.sent) == 2


def test_recovery_sent_once(store):
    s = Sender()
    run(store, [fail()], s, T0)
    run(store, [ok()], s, T0 + timedelta(minutes=5))
    assert len(s.sent) == 2 and "normal" in s.sent[1]
    run(store, [ok()], s, T0 + timedelta(minutes=10))
    assert len(s.sent) == 2
    assert not store.get_alert_state("bridge:notes").is_failing


def test_partial_recovery_mentions_remaining(store):
    s = Sender()
    run(store, [fail("a"), fail("b")], s, T0)
    run(store, [ok("a"), fail("b")], s, T0 + timedelta(minutes=5))
    assert len(s.sent) == 2 and "a" in s.sent[1]


def test_failed_send_is_retried(store):
    s = Sender(fail_times=1)
    run(store, [fail()], s, T0)
    assert s.sent == [] and store.get_alert_state("bridge:notes") is None
    run(store, [fail()], s, T0 + timedelta(minutes=1))
    assert len(s.sent) == 1
