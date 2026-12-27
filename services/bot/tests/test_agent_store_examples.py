from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from app.store import SCHEMA_VERSION, Store

FIXTURE = Path(__file__).parent / "fixtures" / "bot_v2.db"


def _tables(path: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_schema_version_unchanged():
    assert SCHEMA_VERSION == 5


def test_fresh_memory_store_has_agent_tables():
    s = Store(":memory:")
    assert s.agent_turns_recent(0, 10) == []
    assert s.agent_pending_take("x", 0, 10) is None
    s._conn.close()


def test_fresh_file_store_has_tables(tmp_path):
    path = str(tmp_path / "bot.db")
    Store(path)._conn.close()
    assert {"agent_turn", "agent_pending"} <= _tables(path)


def test_existing_v3_database_gets_tables_and_reopen_is_noop(tmp_path):
    path = str(tmp_path / "bot.db")
    shutil.copyfile(FIXTURE, path)
    Store(path)._conn.close()  # v2 -> v3
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE agent_turn")
    conn.execute("DROP TABLE agent_pending")
    conn.commit()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    conn.close()
    assert "agent_turn" not in _tables(path)

    s = Store(path)  # v3 without agent tables
    s.agent_turns_add([("user", "hi", 100)], keep=10)
    s._conn.close()
    assert {"agent_turn", "agent_pending"} <= _tables(path)

    before = _tables(path)
    s2 = Store(path)  # second open changes nothing
    assert s2.agent_turns_recent(0, 10) == [("user", "hi", 100)]
    s2._conn.close()
    assert _tables(path) == before
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    conn.close()


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s._conn.close()


def test_turns_order_limit_and_since(store):
    store.agent_turns_add(
        [("user", "a", 10), ("assistant", "b", 20), ("user", "c", 30), ("assistant", "d", 40)],
        keep=100,
    )
    assert store.agent_turns_recent(0, 3) == [
        ("assistant", "b", 20),
        ("user", "c", 30),
        ("assistant", "d", 40),
    ]
    assert store.agent_turns_recent(30, 10) == [("user", "c", 30), ("assistant", "d", 40)]
    assert store.agent_turns_recent(0, 0) == []


def test_turns_keep_trims_oldest(store):
    store.agent_turns_add([("user", "a", 1), ("assistant", "b", 2)], keep=3)
    store.agent_turns_add([("user", "c", 3), ("assistant", "d", 4)], keep=3)
    assert [t[1] for t in store.agent_turns_recent(0, 10)] == ["b", "c", "d"]


def test_turns_clear_and_purge(store):
    store.agent_turns_add([("user", "a", 1), ("user", "b", 5), ("user", "c", 9)], keep=10)
    assert store.agent_turns_purge(5) == 1
    assert [t[1] for t in store.agent_turns_recent(0, 10)] == ["b", "c"]
    store.agent_turns_clear()
    assert store.agent_turns_recent(0, 10) == []


def test_turns_role_check(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.agent_turns_add([("system", "x", 1)], keep=10)
    assert store.agent_turns_recent(0, 10) == []


def test_pending_take_is_single_use(store):
    store.agent_pending_add("t1", "tool", '{"a":1}', "sum", 100)
    assert store.agent_pending_take("t1", 105, 60) == ("tool", '{"a":1}', "sum")
    assert store.agent_pending_take("t1", 106, 60) is None
    assert store.agent_pending_take("missing", 106, 60) is None


def test_pending_ttl_expired_returns_none_and_deletes(store):
    store.agent_pending_add("t1", "tool", "{}", "s", 100)
    assert store.agent_pending_take("t1", 161, 60) is None
    assert store.agent_pending_take("t1", 101, 60) is None


def test_pending_ttl_boundary_ok(store):
    store.agent_pending_add("t1", "tool", "{}", "s", 100)
    assert store.agent_pending_take("t1", 160, 60) == ("tool", "{}", "s")


def test_pending_max_rows_drops_oldest(store):
    for i in range(7):
        store.agent_pending_add(f"t{i}", "tool", "{}", f"s{i}", 100 + i, max_rows=5)
    assert store.agent_pending_take("t0", 110, 600) is None
    assert store.agent_pending_take("t1", 110, 600) is None
    for i in range(2, 7):
        assert store.agent_pending_take(f"t{i}", 110, 600) is not None


def test_pending_purge(store):
    store.agent_pending_add("old", "tool", "{}", "s", 10)
    store.agent_pending_add("new", "tool", "{}", "s", 50)
    assert store.agent_pending_purge(30) == 1
    assert store.agent_pending_take("old", 51, 600) is None
    assert store.agent_pending_take("new", 51, 600) is not None
