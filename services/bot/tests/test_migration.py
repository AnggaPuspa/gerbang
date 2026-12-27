"""Property 42: the v3 migration keeps every row and is idempotent."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import app.store as store_mod
from app.store import MigrationError, Store

FIXTURE = Path(__file__).parent / "fixtures" / "bot_v2.db"
STEPS = [
    "backup",
    "rebuild_captured_messages",
    "create_tables",
    "alter_ask_answer_message",
    "set_version",
]

V2_SCHEMA = """
CREATE TABLE captured_messages (
    tg_message_id  INTEGER PRIMARY KEY,
    rel_path       TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('text','link','forward')),
    preview        TEXT NOT NULL,
    captured_at    TEXT NOT NULL,
    deleted_at     TEXT
);
CREATE INDEX idx_captured_messages_captured_at ON captured_messages (captured_at);
CREATE TABLE active_quiz (
    id INTEGER PRIMARY KEY CHECK (id = 1), quiz_message_id INTEGER NOT NULL,
    question TEXT NOT NULL, expected_answer TEXT NOT NULL, sources TEXT NOT NULL,
    created_at TEXT NOT NULL, answered_at TEXT
);
CREATE TABLE study_history (
    memory_id TEXT PRIMARY KEY, bank_id TEXT NOT NULL, used_at TEXT NOT NULL
);
CREATE TABLE alert_state (
    check_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, is_failing INTEGER NOT NULL,
    last_sent_at TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE key_cooldowns (
    key_index INTEGER PRIMARY KEY, cooldown_until REAL NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE ask_session (
    id INTEGER PRIMARY KEY CHECK (id = 1), session_id TEXT NOT NULL, bank_id TEXT,
    created_at TEXT NOT NULL, last_active_at TEXT NOT NULL
);
CREATE TABLE ask_turn (
    session_id TEXT NOT NULL, seq INTEGER NOT NULL, question TEXT NOT NULL,
    answer TEXT NOT NULL, PRIMARY KEY (session_id, seq)
);
CREATE TABLE ask_answer_message (
    message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE bot_setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

V2_TABLES = [
    "captured_messages", "active_quiz", "study_history", "alert_state",
    "key_cooldowns", "ask_session", "ask_turn", "ask_answer_message", "bot_setting",
]
NEW_TABLES = ["routine", "routine_run", "routine_draft", "routine_prompt", "capture_retry"]

_txt = st.text(max_size=30)
_ts = st.sampled_from(["2025-01-01T08:00:00+08:00", "2025-06-30T23:59:59+08:00"])


@st.composite
def st_v2_database(draw) -> dict[str, list[tuple]]:
    """Row content for every v2 table."""
    ids = draw(st.lists(st.integers(1, 10**9), unique=True, max_size=8))
    data: dict[str, list[tuple]] = {t: [] for t in V2_TABLES}
    for i in ids:
        data["captured_messages"].append((
            i, draw(_txt) or "n.md", draw(st.sampled_from(["text", "link", "forward"])),
            draw(_txt), draw(_ts), draw(st.none() | _ts),
        ))
    if draw(st.booleans()):
        data["active_quiz"].append((1, draw(st.integers(1, 10**9)), draw(_txt), draw(_txt),
                                    "[]", draw(_ts), draw(st.none() | _ts)))
    for m in draw(st.lists(st.text("abc123", min_size=1, max_size=6), unique=True, max_size=5)):
        data["study_history"].append((m, draw(_txt), draw(_ts)))
    for k in draw(st.lists(st.text("abc", min_size=1, max_size=4), unique=True, max_size=4)):
        data["alert_state"].append((k, draw(_txt), draw(st.integers(0, 1)),
                                    draw(st.none() | _ts), draw(_ts)))
    for k in draw(st.lists(st.integers(0, 5), unique=True, max_size=3)):
        data["key_cooldowns"].append((k, draw(st.floats(0, 1e9)), draw(_txt)))
    if draw(st.booleans()):
        data["ask_session"].append((1, "s1", draw(st.none() | _txt), draw(_ts), draw(_ts)))
        for seq in range(draw(st.integers(0, 4))):
            data["ask_turn"].append(("s1", seq, draw(_txt), draw(_txt)))
    for m in draw(st.lists(st.integers(1, 10**6), unique=True, max_size=4)):
        data["ask_answer_message"].append((m, "s1", draw(_ts)))
    for k in draw(st.lists(st.text("xyz", min_size=1, max_size=4), unique=True, max_size=4)):
        data["bot_setting"].append((k, draw(_txt)))
    return data


def build_v2(path: str, data: dict[str, list[tuple]]) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(V2_SCHEMA)
    for table, rows in data.items():
        for row in rows:
            conn.execute(
                f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row
            )
    conn.execute("PRAGMA user_version=2")
    conn.commit()
    conn.close()


def snapshot(path: str) -> dict[str, list[tuple]]:
    """All v2 columns of every v2 table, ordered, read with a raw connection."""
    conn = sqlite3.connect(path)
    try:
        out = {}
        for t in V2_TABLES:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
            if t == "ask_answer_message":
                cols = cols[:3]
            out[t] = conn.execute(
                f"SELECT {','.join(cols)} FROM {t} ORDER BY 1, 2"
            ).fetchall()
        return out
    finally:
        conn.close()


def version(path: str) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def kind_accepted(path: str, kind: str) -> bool:
    conn = sqlite3.connect(path)
    try:
        conn.execute("BEGIN")
        try:
            conn.execute(
                "INSERT INTO captured_messages VALUES (-1, 'p', ?, 'x', 't', NULL)", (kind,)
            )
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            conn.rollback()
    finally:
        conn.close()


def has_index(path: str) -> bool:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='idx_captured_messages_captured_at'"
        ).fetchone() is not None
    finally:
        conn.close()


def check_migrated(path: str, expected: dict[str, list[tuple]]) -> None:
    assert version(path) == 5
    assert snapshot(path) == expected
    for kind in ("text", "link", "forward", "voice", "photo"):
        assert kind_accepted(path, kind), kind
    for kind in ("audio", "", "TEXT", "video"):
        assert not kind_accepted(path, kind), kind
    assert has_index(path)
    conn = sqlite3.connect(path)
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cols = {r[1] for r in conn.execute("PRAGMA table_info(ask_answer_message)")}
    finally:
        conn.close()
    assert set(NEW_TABLES) <= names
    assert {"bank_id", "turn_seq", "question_message_id"} <= cols


def run_property(data: dict[str, list[tuple]]) -> None:
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "bot.db")
        build_v2(path, data)
        expected = snapshot(path)
        Store(path).close()
        check_migrated(path, expected)
        assert os.path.exists(os.path.join(tmp, "bot.db.pre-v3.bak"))
        # idempotent: second run leaves data and version unchanged
        Store(path).close()
        check_migrated(path, expected)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_failure(data: dict[str, list[tuple]], step: str) -> None:
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, "bot.db")
        build_v2(path, data)
        expected = snapshot(path)

        def hook(name: str) -> None:
            if name == step:
                raise RuntimeError("injected")

        store_mod._MIGRATION_HOOK = hook
        try:
            with pytest.raises(MigrationError) as info:
                Store(path)
        finally:
            store_mod._MIGRATION_HOOK = None
        assert info.value.step == step
        assert version(path) == 2
        assert snapshot(path) == expected
        assert not kind_accepted(path, "voice")  # old CHECK is still in place
        # a later clean start still migrates the same data
        Store(path).close()
        check_migrated(path, expected)
    finally:
        store_mod._MIGRATION_HOOK = None
        shutil.rmtree(tmp, ignore_errors=True)


# Feature: daily-capture-routines-natural-ask, Property 42: The v3 migration keeps every row and is idempotent
# **Validates: Requirements 32.1, 32.2, 32.3, 32.4**
@settings(max_examples=100, deadline=None)
@given(st_v2_database())
def test_property_42_migration_keeps_rows_and_is_idempotent(data):
    run_property(data)


# Feature: daily-capture-routines-natural-ask, Property 42: injected failure at each step
# **Validates: Requirements 32.1, 32.2, 32.3, 32.4**
@settings(max_examples=100, deadline=None)
@given(st_v2_database(), st.sampled_from(STEPS))
def test_property_42_failure_at_any_step_leaves_v2(data, step):
    run_failure(data, step)


# --- checked-in v2 fixture -------------------------------------------------


@pytest.fixture
def fixture_db(tmp_path):
    path = tmp_path / "bot.db"
    shutil.copyfile(FIXTURE, path)
    return str(path)


def test_checked_in_v2_fixture_upgrades_without_loss(fixture_db):
    assert version(fixture_db) == 2
    expected = snapshot(fixture_db)
    assert expected["captured_messages"] and expected["ask_turn"]
    Store(fixture_db).close()
    check_migrated(fixture_db, expected)
    assert os.path.exists(os.path.join(os.path.dirname(fixture_db), "bot.db.pre-v3.bak"))
    Store(fixture_db).close()
    check_migrated(fixture_db, expected)


@pytest.mark.parametrize("step", STEPS)
def test_checked_in_v2_fixture_failure_at_each_step(fixture_db, step):
    expected = snapshot(fixture_db)

    def hook(name: str) -> None:
        if name == step:
            raise RuntimeError("injected")

    store_mod._MIGRATION_HOOK = hook
    try:
        with pytest.raises(MigrationError) as info:
            Store(fixture_db)
    finally:
        store_mod._MIGRATION_HOOK = None
    assert info.value.step == step
    assert version(fixture_db) == 2
    assert snapshot(fixture_db) == expected
    assert not kind_accepted(fixture_db, "photo")
