"""Property tests for Ask_Session logic."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from hypothesis import given, strategies as st

from app.memory.history import is_expired, session_is_active

_times = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.just(timezone.utc),
)
_idle = st.integers(min_value=1, max_value=240)
_seconds = st.integers(min_value=0, max_value=10 * 24 * 3600)


# Feature: daily-capture-routines-natural-ask, Property 4: One shared activity function with an inclusive boundary
# **Validates: Requirements 28.3, 28.4**
@given(last=_times, elapsed=_seconds, idle=_idle)
def test_activity_is_negation_of_expiry(last, elapsed, idle):
    now = last + timedelta(seconds=elapsed)
    assert session_is_active(last, now, idle) == (not is_expired(last, now, idle))
    assert session_is_active(last, now, idle) == (elapsed <= idle * 60)


# Feature: daily-capture-routines-natural-ask, Property 4: One shared activity function with an inclusive boundary
# **Validates: Requirements 28.3, 28.4**
@given(last=_times, idle=_idle, extra=st.integers(min_value=0, max_value=100000))
def test_boundary_inclusive_and_inactive_is_monotonic(last, idle, extra):
    limit = timedelta(minutes=idle)
    assert session_is_active(last, last + limit, idle)
    assert not session_is_active(last, last + limit + timedelta(microseconds=1), idle)
    # once inactive, every later time stays inactive
    later = last + limit + timedelta(seconds=1 + extra)
    assert not session_is_active(last, later, idle)


# --- Property 36: reopening ---------------------------------------------------
import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from app import texts  # noqa: E402
from app.ai.openrouter import AIUnavailable  # noqa: E402
from app.memory import followup, session_ui  # noqa: E402
from app.memory.hindsight import Fact, HindsightError  # noqa: E402
from app.store import LOCAL_TZ, Store, to_local_iso  # noqa: E402
from tests.test_ask import FakeReader  # noqa: E402

_REOPEN_IDLE = 30
_REOPEN_MAX_TURNS = 5
_REPLIED_ID = 100
_banks = st.one_of(st.none(), st.sampled_from(["personal", "app-alpha", "courses"]))
_ctx_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1,
    max_size=2500,
).filter(lambda s: s.strip() != "")


class _ReopenRouter:
    def __init__(self, error=None):
        self.error = error

    async def chat(self, messages, **kw):
        if messages[0]["content"] == texts.REWRITE_SYSTEM_PROMPT:
            return SimpleNamespace(text="kueri mandiri")
        if self.error:
            raise self.error
        return SimpleNamespace(text="Jawaban baru.")


class _ReopenMessage:
    def __init__(self, text, context):
        self.text = text
        self.message_id = 400
        self.reply_to_message = SimpleNamespace(message_id=_REPLIED_ID, text=context)
        self.next_id = 500
        self.sent = []

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id)


def _reopen_snapshot(store, now):
    s = store.get_ask_session(now, _REOPEN_IDLE)
    if s is None:
        return None
    return (s.session_id, s.bank_id, [(t.seq, t.question, t.answer) for t in store.get_turns(s.session_id)])


# Feature: daily-capture-routines-natural-ask, Property 36: Reopening carries the bank and leaves exactly one session
# **Validates: Requirements 21.3, 23.2, 23.3, 23.4**
@given(
    prior=st.sampled_from(["none", "active", "ended"]),
    stored_bank=_banks,
    context=_ctx_text,
    failure=st.sampled_from([None, "hindsight", "ai"]),
)
def test_reopen_carries_bank_and_leaves_one_session(prior, stored_bank, context, failure):
    store = Store(":memory:")
    try:
        now = datetime.now(LOCAL_TZ)
        now_iso = to_local_iso(now)
        # An earlier session whose answer message is the one replied to.
        store.open_ask_session(stored_bank, "Q lama", "A lama", [_REPLIED_ID], now_iso, _REOPEN_MAX_TURNS)
        if prior == "none" or prior == "ended":
            session_ui.end_session(store, now, _REOPEN_IDLE)
        if prior == "active":
            store.open_ask_session("personal", "Q aktif", "A aktif", [101], now_iso, _REOPEN_MAX_TURNS)
        before = _reopen_snapshot(store, now)

        banks = ("personal", "app-alpha", "courses")
        reader = FakeReader(
            discovered=banks,
            data={b: [Fact("1", "fakta")] for b in banks},
            error=HindsightError("down") if failure == "hindsight" else None,
        )
        router = _ReopenRouter(AIUnavailable("down") if failure == "ai" else None)
        settings = SimpleNamespace(
            followup_max_turns=_REOPEN_MAX_TURNS, followup_idle_minutes=_REOPEN_IDLE
        )
        ctx = SimpleNamespace(
            application=SimpleNamespace(
                bot_data={"store": store, "settings": settings, "router": router, "hindsight": reader}
            )
        )
        msg = _ReopenMessage("lanjutkan", context)
        asyncio.run(followup.reopen_handler(SimpleNamespace(effective_message=msg), ctx))

        after = _reopen_snapshot(store, datetime.now(LOCAL_TZ))
        if failure is not None:
            assert after == before
        else:
            assert after is not None
            _, bank, turns = after
            assert bank == stored_bank
            assert turns[0][2] == context[:1500]
            assert len(turns) == 2
            rows = store._conn.execute("SELECT COUNT(*) FROM ask_session").fetchone()[0]
            assert rows == 1
        captured = store._conn.execute("SELECT COUNT(*) FROM captured_messages").fetchone()[0]
        assert captured == 0
    finally:
        store.close()


# --- Property 38: stale buttons -----------------------------------------------
class _StaleQuery:
    def __init__(self, data, message_id):
        self.data = data
        self.message = SimpleNamespace(message_id=message_id, chat_id=1, reply_to_message=None)
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)


class _StaleBot:
    def __init__(self):
        self.calls = []

    async def edit_message_reply_markup(self, **kw):
        self.calls.append(("edit", kw))

    async def send_message(self, *a, **kw):
        self.calls.append(("send", a))


# Feature: daily-capture-routines-natural-ask, Property 38: Buttons of an old session cannot act on the current one
# **Validates: Requirements 24.5**
@given(
    action=st.sampled_from(["e", "n", "c", "b", "r"]),
    old_prefix=st.text(alphabet="0123456789abcdef", min_size=8, max_size=8),
)
def test_stale_buttons_change_nothing(action, old_prefix):
    store = Store(":memory:")
    try:
        now = datetime.now(LOCAL_TZ)
        store.open_ask_session("personal", "Q", "A", [101], to_local_iso(now), _REOPEN_MAX_TURNS)
        current = store.get_ask_session(now, _REOPEN_IDLE)
        if old_prefix == session_ui.sid8(current.session_id):
            old_prefix = ("0" if old_prefix[0] != "0" else "1") + old_prefix[1:]
        before = _reopen_snapshot(store, now)
        before_active = current.last_active_at

        bot = _StaleBot()
        settings = SimpleNamespace(
            followup_max_turns=_REOPEN_MAX_TURNS, followup_idle_minutes=_REOPEN_IDLE
        )
        ctx = SimpleNamespace(
            bot=bot,
            application=SimpleNamespace(bot_data={"store": store, "settings": settings}),
        )
        query = _StaleQuery(f"aq:{action}:{old_prefix}", 101)
        asyncio.run(session_ui.session_callback(SimpleNamespace(callback_query=query), ctx))

        assert query.answers == [texts.SESSION_BUTTON_STALE]
        assert bot.calls == []
        assert _reopen_snapshot(store, now) == before
        assert store.get_ask_session(now, _REOPEN_IDLE).last_active_at == before_active
    finally:
        store.close()


# --- Property 37: session expiry notices -------------------------------------
from app.routines.engine import RoutineEngine  # noqa: E402
from app.routines.repo import RoutineRepo  # noqa: E402
from tests.conftest import FakeBot, FakeClock  # noqa: E402

_EXPIRY_START = datetime(2030, 1, 1, tzinfo=timezone.utc)
_steps = st.lists(
    st.tuples(st.integers(min_value=1, max_value=30), st.sampled_from(["none", "none", "end", "new"])),
    min_size=1,
    max_size=40,
)


# Feature: daily-capture-routines-natural-ask, Property 37: Session expiry sends at most one notice, within 60 seconds
# **Validates: Requirements 25.3, 25.4, 25.5**
@given(idle=st.integers(min_value=1, max_value=3), steps=_steps, downtime=st.integers(min_value=0, max_value=7200))
def test_session_expiry_notice_once_within_60_seconds(idle, steps, downtime):
    store = Store(":memory:")
    try:
        clock = FakeClock(_EXPIRY_START)
        bot = FakeBot()
        engine = RoutineEngine(RoutineRepo(store), store, object(), bot, 42, clock, idle)
        limit = timedelta(minutes=idle)
        next_msg = [1000]

        def open_session():
            next_msg[0] += 1
            store.open_ask_session(None, "q", "a", [next_msg[0]], clock.now().isoformat(), 5)
            return {"msg": next_msg[0], "expires": clock.now() + limit}

        async def run():
            # Startup: a session that expired during downtime is purged silently.
            stale = open_session()
            clock.advance(idle * 60 + 1 + downtime)
            store.purge_ask_data(clock.now(), idle)
            await engine.sweep_sessions()
            assert bot.calls == []
            assert store.get_ask_session(clock.now(), idle) is None

            live = open_session()
            for dt, action in steps:
                clock.advance(dt)
                before = len(bot.calls)
                await engine.sweep_sessions()
                new_calls = bot.calls[before:]
                if live is not None and clock.now() > live["expires"]:
                    names = [n for n, _ in new_calls]
                    assert names == ["edit_message_reply_markup", "send_message"]
                    assert new_calls[0][1]["message_id"] == live["msg"]
                    assert new_calls[0][1]["reply_markup"] is None
                    assert new_calls[1][1]["disable_notification"] is True
                    assert timedelta(0) < clock.now() - live["expires"] <= timedelta(seconds=60)
                    live = None
                else:
                    assert new_calls == []
                if action == "end":
                    store.end_ask_session()
                    live = None
                elif action == "new":
                    live = open_session()
            # Past every possible expiry: at most one more notice, then silence.
            clock.advance(idle * 60 + 31)
            await engine.sweep_sessions()
            before = len(bot.calls)
            await engine.sweep_sessions()
            assert len(bot.calls) == before

        asyncio.run(run())
        sends = [n for n, _ in bot.calls if n == "send_message"]
        edits = [n for n, _ in bot.calls if n == "edit_message_reply_markup"]
        assert len(sends) == len(edits)
    finally:
        store.close()
