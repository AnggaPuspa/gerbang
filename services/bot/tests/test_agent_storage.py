"""Property tests for agent chat context and pending confirmations (task 3.3)."""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.agent import context, pending
from app.store import Store

BASE = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
SETTINGS = settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

TEXT_ALPHABET = "abcxyz 019\n\u00e9\u2026"
SHORT = st.text(alphabet=TEXT_ALPHABET, min_size=0, max_size=30)
LONG = st.text(alphabet=TEXT_ALPHABET, min_size=0, max_size=4000)
TEXT = st.one_of(SHORT, SHORT, LONG)


def _count(store: Store, table: str) -> int:
    with store._lock:
        return store._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _expected_cut(text: str) -> str:
    return context.shorten(text, 1500)


def _new_store(tmp: str) -> Store:
    return Store(str(Path(tmp) / "state" / "bot.db"))


# ---------------------------------------------------------------- context
CTX_OP = st.one_of(
    st.tuples(st.just("append"), TEXT, TEXT, st.integers(0, 600)),
    st.tuples(st.just("reset")),
    st.tuples(st.just("jump"), st.integers(0, 50 * 3600)),
    st.tuples(st.just("query"), st.integers(-1, 25), st.integers(1, 24)),
)


# Feature: personal-agent, Property 15: Chat context
# **Validates: Requirements 2.1, 2.2, 2.3**
@SETTINGS
@given(ops=st.lists(CTX_OP, min_size=1, max_size=40))
def test_property_15_chat_context(ops):
    with tempfile.TemporaryDirectory() as tmp:
        store = _new_store(tmp)
        try:
            now = BASE
            model: list[tuple[str, str, int]] = []  # role, stored content, ts

            def check(turns: int, idle: int) -> None:
                got = context.recent(store, now, turns, idle)
                if turns <= 0:
                    assert got == []
                    return
                since = int((now - timedelta(hours=idle)).timestamp())
                want = [r for r in model if r[2] >= since][-2 * turns:]
                assert len(got) <= 2 * turns
                assert got == [{"role": r, "content": c} for r, c, _ in want]
                for m in got:
                    assert len(m["content"]) <= 1500
                assert _count(store, "agent_turn") <= 40

            for op in ops:
                kind = op[0]
                if kind == "append":
                    _, user, assistant, dt = op
                    now = now + timedelta(seconds=dt)
                    context.append(store, user, assistant, now)
                    ts = int(now.timestamp())
                    model.append(("user", _expected_cut(user), ts))
                    model.append(("assistant", _expected_cut(assistant), ts))
                    model = model[-40:]
                    # content equals the original text whenever it fits
                    rows = store.agent_turns_recent(0, 2)
                    if len(user) <= 1500:
                        assert rows[0][1] == user
                    if len(assistant) <= 1500:
                        assert rows[1][1] == assistant
                elif kind == "reset":
                    context.reset(store)
                    model = []
                    assert context.recent(store, now, 100, 24) == []
                    assert _count(store, "agent_turn") == 0
                elif kind == "jump":
                    now = now + timedelta(seconds=op[1])
                else:
                    check(op[1], op[2])
                assert _count(store, "agent_turn") <= 40
            check(8, 12)
            check(0, 12)
        finally:
            store.close()


# ---------------------------------------------------------------- pending
ARG_VALUE = st.recursive(
    st.one_of(
        st.none(), st.booleans(), st.integers(-1000, 1000),
        st.text(alphabet=TEXT_ALPHABET, max_size=20),
    ),
    lambda inner: st.one_of(
        st.lists(inner, max_size=3),
        st.dictionaries(st.text(alphabet="abc_", min_size=1, max_size=5), inner, max_size=3),
    ),
    max_leaves=8,
)
ARGS = st.dictionaries(st.text(alphabet="abcd_", min_size=1, max_size=6), ARG_VALUE, max_size=4)
SUMMARY = st.text(alphabet=TEXT_ALPHABET, max_size=60)
MALFORMED = st.one_of(
    st.text(alphabet="abc-_ !?\u00e9", max_size=7),            # too short / bad chars
    st.text(alphabet="abc-_", min_size=33, max_size=40),       # too long
    st.text(alphabet="abcdefgh1234 !", min_size=8, max_size=20).filter(
        lambda s: " " in s or "!" in s
    ),
    st.just(""),
)
UNKNOWN = st.text(alphabet="ABCabc0123-_", min_size=8, max_size=32)

PEND_OP = st.one_of(
    st.tuples(st.just("create"), ARGS, SUMMARY, st.integers(0, 300)),
    st.tuples(
        st.just("take"), st.integers(0, 10),
        st.one_of(st.integers(0, 1200), st.sampled_from([599, 600, 601])),
    ),
    st.tuples(st.just("bad"), MALFORMED),
    st.tuples(st.just("unknown"), UNKNOWN),
)


# Feature: personal-agent, Property 11: Confirmation is one-time and enforced by code
# **Validates: Requirements 11.2**
@SETTINGS
@given(ops=st.lists(PEND_OP, min_size=1, max_size=40))
def test_property_11_pending_token_is_one_time(ops):
    with tempfile.TemporaryDirectory() as tmp:
        store = _new_store(tmp)
        try:
            now = BASE
            live: list[dict] = []   # model of rows, oldest first
            issued: list[dict] = []  # everything ever created
            for op in ops:
                kind = op[0]
                if kind == "create":
                    _, args, summary, dt = op
                    now = now + timedelta(seconds=dt)
                    token = pending.create(store, "tool_x", args, summary, now)
                    entry = {"token": token, "args": args, "summary": summary,
                             "ts": int(now.timestamp())}
                    live.append(entry)
                    issued.append(entry)
                    live = live[-5:]
                elif kind == "take":
                    if not issued:
                        continue
                    entry = issued[op[1] % len(issued)]
                    at = datetime.fromtimestamp(entry["ts"] + op[2], tz=timezone.utc)
                    got = pending.take(store, entry["token"], at)
                    if entry in live:
                        live.remove(entry)
                        if op[2] <= 600:
                            assert got is not None
                            assert got.tool == "tool_x"
                            assert got.args == json.loads(json.dumps(entry["args"]))
                            assert got.summary == entry["summary"]
                        else:
                            assert got is None
                    else:
                        assert got is None  # dropped, used or expired: nothing
                    # second use never works, at any time
                    assert pending.take(store, entry["token"], at) is None
                else:
                    token = op[1]
                    before = _count(store, "agent_pending")
                    if token in {e["token"] for e in issued}:
                        continue
                    assert pending.take(store, token, now) is None
                    assert _count(store, "agent_pending") == before
                assert _count(store, "agent_pending") == len(live)
                assert len(live) <= 5
                with store._lock:
                    tokens = {r[0] for r in store._conn.execute(
                        "SELECT token FROM agent_pending").fetchall()}
                assert tokens == {e["token"] for e in live}
        finally:
            store.close()


# Feature: personal-agent, Property 11: Confirmation is one-time and enforced by code
# **Validates: Requirements 11.2**
@SETTINGS
@given(
    n=st.integers(1, 15),
    age=st.integers(0, 1500),
    args=ARGS,
    summary=SUMMARY,
)
def test_property_11_ttl_boundary_and_oldest_dropped_first(n, age, args, summary):
    with tempfile.TemporaryDirectory() as tmp:
        store = _new_store(tmp)
        try:
            tokens = [
                pending.create(store, "t", args, summary, BASE + timedelta(seconds=i))
                for i in range(n)
            ]
            assert _count(store, "agent_pending") == min(n, 5)
            kept = tokens[-5:]
            for t in tokens[:-5]:
                assert pending.take(store, t, BASE) is None
            newest = kept[-1]
            created = BASE + timedelta(seconds=n - 1)
            got = pending.take(store, newest, created + timedelta(seconds=age))
            if age <= pending.PENDING_TTL_SECONDS:
                assert got is not None and got.args == json.loads(json.dumps(args))
            else:
                assert got is None
            assert pending.take(store, newest, created) is None
        finally:
            store.close()
