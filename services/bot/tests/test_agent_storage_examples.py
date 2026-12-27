"""Example tests for agent chat context and pending actions (task 3.2)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from app.agent import context, pending
from app.routines.engine import RoutineEngine
from app.store import Store
from tests.conftest import FakeBot, FakeClock

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "state" / "bot.db"))
    try:
        yield s
    finally:
        s.close()


# ------------------------------------------------------------------ context
def test_recent_orders_oldest_first(store):
    context.append(store, "u1", "a1", NOW)
    context.append(store, "u2", "a2", NOW + timedelta(minutes=1))
    got = context.recent(store, NOW + timedelta(minutes=2), 5, 6)
    assert got == [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]


def test_turns_are_pairs_so_limit_is_two_rows_per_turn(store):
    for i in range(4):
        context.append(store, f"u{i}", f"a{i}", NOW)
    got = context.recent(store, NOW, 2, 6)
    assert [m["content"] for m in got] == ["u2", "a2", "u3", "a3"]


def test_truncation_to_1500_keeps_head_and_tail_only_when_longer(store):
    long_answer = "awal " + "y" * 1600 + " Mau kubuatkan outline laporannya?"
    context.append(store, "x" * 1500, long_answer, NOW)
    got = context.recent(store, NOW, 1, 6)
    assert got[0]["content"] == "x" * 1500
    cut = got[1]["content"]
    assert len(cut) <= 1500
    assert cut.startswith("awal ") and cut.endswith("Mau kubuatkan outline laporannya?")
    assert context.MARKER in cut


def test_keeps_newest_40_rows(store):
    for i in range(30):
        context.append(store, f"u{i}", f"a{i}", NOW)
    got = context.recent(store, NOW, 100, 6)
    assert len(got) == 40
    assert got[0]["content"] == "u10"
    assert got[-1]["content"] == "a29"


def test_idle_cutoff_excludes_old_rows(store):
    context.append(store, "old", "old", NOW - timedelta(hours=7))
    context.append(store, "new", "new", NOW - timedelta(hours=1))
    got = context.recent(store, NOW, 5, 6)
    assert [m["content"] for m in got] == ["new", "new"]


def test_turns_zero_returns_empty(store):
    context.append(store, "u", "a", NOW)
    assert context.recent(store, NOW, 0, 6) == []


def test_reset_clears(store):
    context.append(store, "u", "a", NOW)
    context.reset(store)
    assert context.recent(store, NOW, 5, 6) == []


def test_context_purge_older_than_7_days(store):
    context.append(store, "old", "old", NOW - timedelta(days=8))
    context.append(store, "new", "new", NOW - timedelta(days=6))
    assert context.purge(store, NOW) == 2
    got = context.recent(store, NOW, 5, 24 * 30)
    assert [m["content"] for m in got] == ["new", "new"]


# ------------------------------------------------------------------ pending
def test_token_length_and_charset(store):
    token = pending.create(store, "note_delete", {"p": 1}, "hapus", NOW)
    assert len(token) == 16
    assert re.fullmatch(r"[A-Za-z0-9_-]{16}", token)


def test_take_round_trips_args_and_is_single_use(store):
    args = {"path": "a/b.md", "n": 3, "t": "é", "l": [1, 2]}
    token = pending.create(store, "note_delete", args, "ringkas", NOW)
    got = pending.take(store, token, NOW + timedelta(seconds=5))
    assert got == pending.PendingAction("note_delete", args, "ringkas")
    assert pending.take(store, token, NOW + timedelta(seconds=6)) is None


def test_ttl_boundary(store):
    assert pending.PENDING_TTL_SECONDS == 600
    t1 = pending.create(store, "t", {}, "s", NOW)
    assert pending.take(store, t1, NOW + timedelta(seconds=600)) is not None
    t2 = pending.create(store, "t", {}, "s", NOW)
    assert pending.take(store, t2, NOW + timedelta(seconds=601)) is None


def test_unknown_and_malformed_tokens(store):
    assert pending.take(store, "A" * 16, NOW) is None
    for bad in ["", "short", "bad token!!!!!!!", "x" * 33, "a;b'--ccccccc"]:
        assert pending.take(store, bad, NOW) is None


def test_malformed_stored_json_returns_none(store):
    store.agent_pending_add("tok_12345678", "t", "{not json", "s", int(NOW.timestamp()))
    assert pending.take(store, "tok_12345678", NOW) is None


def test_max_five_pending_rows(store):
    tokens = [pending.create(store, "t", {"i": i}, "s", NOW) for i in range(6)]
    assert pending.take(store, tokens[0], NOW) is None
    assert pending.take(store, tokens[5], NOW) is not None


def test_pending_purge_older_than_one_hour(store):
    old = pending.create(store, "t", {}, "s", NOW - timedelta(hours=2))
    fresh = pending.create(store, "t", {}, "s", NOW - timedelta(minutes=30))
    assert pending.purge(store, NOW) == 1
    assert pending.take(store, old, NOW) is None
    assert pending.take(store, fresh, NOW - timedelta(minutes=29)) is not None


# ------------------------------------------------------------- persistence
def test_reopened_database_keeps_data(tmp_path):
    path = str(tmp_path / "state" / "bot.db")
    s1 = Store(path)
    try:
        context.append(s1, "u", "a", NOW)
        token = pending.create(s1, "tool", {"k": "v"}, "sum", NOW)
    finally:
        s1.close()
    s2 = Store(path)
    try:
        assert len(context.recent(s2, NOW, 5, 6)) == 2
        got = pending.take(s2, token, NOW)
        assert got is not None and got.args == {"k": "v"}
    finally:
        s2.close()


# ------------------------------------------------------------ housekeeping
class _Repo:
    def purge_housekeeping(self, now):
        pass


def test_housekeeping_calls_agent_purges(store, monkeypatch):
    calls = []
    monkeypatch.setattr("app.routines.engine.agent_context.purge",
                        lambda s, n: calls.append(("ctx", s, n)))
    monkeypatch.setattr("app.routines.engine.agent_pending.purge",
                        lambda s, n: calls.append(("pend", s, n)))
    engine = RoutineEngine(_Repo(), store, None, FakeBot(), 42, FakeClock(NOW), 15)
    engine._housekeeping(NOW)
    assert [c[0] for c in calls] == ["ctx", "pend"]
    assert all(c[1] is store and c[2] == NOW for c in calls)


def test_housekeeping_survives_agent_purge_failure(store, monkeypatch):
    def boom(s, n):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("app.routines.engine.agent_context.purge", boom)
    engine = RoutineEngine(_Repo(), store, None, FakeBot(), 42, FakeClock(NOW), 15)
    engine._housekeeping(NOW)  # must not raise
