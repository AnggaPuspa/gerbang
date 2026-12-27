"""Unit tests for app/store.py. Validates: Requirements 4.7"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

import pytest

from app.store import SCHEMA_VERSION, Store, to_local_iso


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "state" / "bot.db"))
    yield s
    s.close()


def _add(store, mid, at="2025-01-10T09:00:00+08:00", kind="text"):
    return store.insert_capture(mid, f"2025/n-{mid}.md", kind, f"p{mid}", at)


def test_insert_and_duplicate(store):
    assert _add(store, 1) is True
    assert _add(store, 1) is False
    c = store.get_capture(1)
    assert c is not None and c.rel_path == "2025/n-1.md" and c.deleted_at is None


def test_invalid_kind_rejected(store):
    with pytest.raises(ValueError):
        store.insert_capture(1, "a.md", "bogus", "p", "2025-01-10T09:00:00+08:00")


def test_exists(store):
    assert store.capture_exists(5) is False
    _add(store, 5)
    assert store.capture_exists(5) is True
    assert store.get_capture(99) is None


def test_latest_and_last_n(store):
    assert store.latest_capture() is None
    assert store.last_captures(5) == []
    _add(store, 1, "2025-01-10T09:00:00+08:00")
    _add(store, 3, "2025-01-10T11:00:00+08:00")
    _add(store, 2, "2025-01-10T10:00:00+08:00")
    assert store.latest_capture().tg_message_id == 3
    assert [c.tg_message_id for c in store.last_captures(2)] == [3, 2]
    assert [c.tg_message_id for c in store.last_captures()] == [3, 2, 1]
    assert store.last_captures(0) == []


def test_mark_deleted_excludes_from_latest(store):
    _add(store, 1, "2025-01-10T09:00:00+08:00")
    _add(store, 2, "2025-01-10T10:00:00+08:00")
    assert store.mark_deleted(2, "2025-01-10T12:00:00+08:00") is True
    assert store.mark_deleted(2, "2025-01-10T12:05:00+08:00") is False
    assert store.mark_deleted(404, "2025-01-10T12:00:00+08:00") is False
    assert store.latest_capture().tg_message_id == 1
    assert store.get_capture(2).deleted_at == "2025-01-10T12:00:00+08:00"
    assert store.capture_exists(2) is True


def test_counts_per_wita_day(store):
    _add(store, 1, "2025-01-10T00:30:00+08:00")
    _add(store, 2, "2025-01-10T23:59:00+08:00")
    _add(store, 3, "2025-01-11T00:00:00+08:00")
    store.mark_deleted(2, "2025-01-11T01:00:00+08:00")
    d10 = store.count_captures_on(date(2025, 1, 10))
    assert (d10.captured, d10.deleted) == (2, 1)
    d11 = store.count_captures_on(date(2025, 1, 11))
    assert (d11.captured, d11.deleted) == (1, 0)
    assert store.count_captures_on(date(2025, 1, 12)) == type(d10)(0, 0)


def test_to_wita_iso():
    utc = datetime(2025, 1, 10, 16, 30, 45, tzinfo=timezone.utc)
    assert to_local_iso(utc) == "2025-01-11T00:30:45+08:00"
    with pytest.raises(ValueError):
        to_local_iso(datetime(2025, 1, 10))


def test_schema_idempotent_and_data_kept(tmp_path):
    path = str(tmp_path / "bot.db")
    s1 = Store(path)
    _add(s1, 1)
    s1.close()
    s2 = Store(path)
    assert s2.capture_exists(1)
    s2.close()
    conn = sqlite3.connect(path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {
        "captured_messages",
        "active_quiz",
        "study_history",
        "alert_state",
        "key_cooldowns",
    } <= tables


def test_wal_and_user_version(tmp_path):
    path = str(tmp_path / "bot.db")
    Store(path).close()
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 5
    conn.close()


def test_settings_roundtrip_and_overwrite():
    store = Store(":memory:")
    assert store.get_setting("k") is None
    store.set_setting("k", "v1")
    store.set_setting("k", "v2")
    assert store.get_setting("k") == "v2"


def test_reset_study_history_for_is_scoped_and_chunked():
    store = Store(":memory:")
    ids = [f"m{i}" for i in range(1203)]
    store.record_study_use("b", ids + ["keep"], "2026-01-01T00:00:00+08:00")
    store.record_study_use("other", ["o1"], "2026-01-01T00:00:00+08:00")
    assert store.reset_study_history_for("b", ids) == 1203
    assert store.recent_study_ids("b") == {"keep"}
    assert store.recent_study_ids("other") == {"o1"}
    assert store.reset_study_history_for("b", []) == 0
