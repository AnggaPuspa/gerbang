"""Unit tests for the follow-up session and settings additions to app/store.py.

Validates: Requirements 2.6, 3.6, 4.5, 4.6, 9.8, 13.3
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from app.memory.history import AnswerState
from app.store import SCHEMA_VERSION, LOCAL_TZ, Store, to_local_iso

IDLE = 30
MAX_TURNS = 5
T0 = datetime(2025, 3, 1, 9, 0, tzinfo=LOCAL_TZ)


def _iso(moment: datetime) -> str:
    return to_local_iso(moment)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    yield s
    s.close()


def _open(store, now=T0, ids=(10, 11), bank="b1", q="q1", a="a1"):
    return store.open_ask_session(bank, q, a, list(ids), _iso(now), MAX_TURNS)


# --- schema -----------------------------------------------------------


def test_schema_opens_twice_and_version(tmp_path):
    path = str(tmp_path / "bot.db")
    first = Store(path)
    first.set_setting("k", "v")
    first.close()
    second = Store(path)
    try:
        assert second.get_setting("k") == "v"
        assert SCHEMA_VERSION == 5
        assert second._conn.execute("PRAGMA user_version").fetchone()[0] == 5
    finally:
        second.close()


def test_new_tables_exist_and_ask_turn_has_no_facts(store):
    names = {
        r[0]
        for r in store._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"bot_setting", "ask_session", "ask_turn", "ask_answer_message"} <= names
    cols = {r["name"] for r in store._conn.execute("PRAGMA table_info(ask_turn)")}
    assert cols == {"session_id", "seq", "question", "answer"}
    assert "facts" not in cols


# --- session lifecycle ------------------------------------------------


def test_open_session_and_turns(store):
    s = _open(store)
    got = store.get_ask_session(T0, IDLE)
    assert got == s and got.bank_id == "b1"
    turns = store.get_turns(s.session_id)
    assert [(t.seq, t.question, t.answer) for t in turns] == [(1, "q1", "a1")]


def test_replace_deletes_old_text_keeps_old_ids(store):
    old = _open(store, ids=(10,))
    new = _open(store, now=T0 + timedelta(minutes=1), ids=(20,), q="q2", a="a2")
    assert new.session_id != old.session_id
    assert store.get_turns(old.session_id) == []
    assert [t.question for t in store.get_turns(new.session_id)] == ["q2"]
    now = T0 + timedelta(minutes=2)
    assert store.answer_message_state(10, now, IDLE) is AnswerState.ENDED
    assert store.answer_message_state(20, now, IDLE) is AnswerState.ACTIVE


def test_append_turn_trims_and_refreshes_activity(store):
    s = _open(store)
    later = T0 + timedelta(minutes=5)
    for i in range(2, 9):
        assert store.append_turn(s.session_id, f"q{i}", f"a{i}", [100 + i], _iso(later), 3)
    turns = store.get_turns(s.session_id)
    assert [t.seq for t in turns] == [6, 7, 8]
    assert store.get_ask_session(later, IDLE).last_active_at == _iso(later)


def test_append_to_stale_session_is_rejected(store):
    s = _open(store)
    _open(store, now=T0 + timedelta(minutes=1))
    assert store.append_turn(s.session_id, "q", "a", [1], _iso(T0), MAX_TURNS) is False
    assert store.get_turns(s.session_id) == []


def test_end_session_keeps_reply_target_ended(store):
    s = _open(store)
    assert store.end_ask_session() is True
    assert store.end_ask_session() is False
    assert store.get_ask_session(T0, IDLE) is None
    assert store.get_turns(s.session_id) == []
    assert store.answer_message_state(10, T0, IDLE) is AnswerState.ENDED
    assert store.answer_message_state(999, T0, IDLE) is AnswerState.UNKNOWN


def test_expiry_with_injected_clock_deletes_text(store):
    s = _open(store)
    edge = T0 + timedelta(minutes=IDLE)
    assert store.get_ask_session(edge, IDLE) is not None  # not strictly greater
    past = edge + timedelta(seconds=1)
    assert store.get_ask_session(past, IDLE) is None
    assert store.expire_ask_session(past, IDLE) is not None
    assert store.expire_ask_session(past, IDLE) is None
    assert store.get_turns(s.session_id) == []
    assert store.answer_message_state(10, past, IDLE) is AnswerState.ENDED


def test_message_ids_purged_after_30_days(store):
    _open(store, ids=(10,))
    store.end_ask_session()
    day29 = T0 + timedelta(days=29)
    store.purge_ask_data(day29, IDLE)
    assert store.answer_message_state(10, day29, IDLE) is AnswerState.ENDED
    day31 = T0 + timedelta(days=31)
    store.purge_ask_data(day31, IDLE)
    assert store.answer_message_state(10, day31, IDLE) is AnswerState.UNKNOWN


def test_startup_purge_removes_expired_text(store):
    s = _open(store)
    store.purge_ask_data(T0 + timedelta(minutes=IDLE + 1), IDLE)
    rows = store._conn.execute("SELECT COUNT(*) FROM ask_turn").fetchone()[0]
    assert rows == 0
    assert store._conn.execute("SELECT COUNT(*) FROM ask_session").fetchone()[0] == 0
    assert store.get_turns(s.session_id) == []


# --- settings ---------------------------------------------------------


def test_setting_round_trip_and_overwrite(store):
    assert store.get_setting("active_matkul") is None
    store.set_setting("active_matkul", "A")
    assert store.get_setting("active_matkul") == "A"
    store.set_setting("active_matkul", "B")
    assert store.get_setting("active_matkul") == "B"


def test_changing_setting_leaves_active_quiz_untouched(store):
    store.set_active_quiz(7, "Q?", "ans", ["m1"], _iso(T0))
    before = store.get_active_quiz()
    store.set_setting("active_matkul", "A")
    store.set_setting("active_matkul", "B")
    assert store.get_active_quiz() == before
