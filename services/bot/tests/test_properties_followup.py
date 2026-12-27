# Feature: followup-chat-and-course-quiz
# Property-based tests (Hypothesis) for follow-up chat: history window, store
# turns, expiry, routing, rewrite cleanup and config parsing.
# Each test carries "# Feature: followup-chat-and-course-quiz, Property N: <title>".
from __future__ import annotations

import pytest

pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402,F401

settings.register_profile(
    "followup",
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.load_profile("followup")


# --- Property 1 (task 2.2) ---------------------------------------------------
from app.memory.history import (  # noqa: E402
    MAX_HISTORY_CHARS,
    Turn,
    budget_turns,
    window_turns,
)

_text = st.text(max_size=3000)


@st.composite
def _turn_lists(draw) -> list[Turn]:
    pairs = draw(st.lists(st.tuples(_text, _text), max_size=15))
    return [Turn(seq=i + 1, question=q, answer=a) for i, (q, a) in enumerate(pairs)]


# Feature: followup-chat-and-course-quiz, Property 1: History window respects turn and character limits
@given(turns=_turn_lists(), max_turns=st.integers(min_value=1, max_value=10))
def test_history_window_limits(turns: list[Turn], max_turns: int) -> None:
    """**Validates: Requirements 4.1, 4.2**"""
    result = budget_turns(window_turns(turns, max_turns))

    assert len(result) <= max_turns
    assert sum(len(t.question) + len(t.answer) for t in result) <= MAX_HISTORY_CHARS
    # Whole, original turn objects, in order, as a contiguous run ending at the newest turn.
    if result:
        assert result == turns[len(turns) - len(result):]
    else:
        # Nothing fits only when the newest turn alone exceeds the budget (or no turns).
        assert not turns or len(turns[-1].question) + len(turns[-1].answer) > MAX_HISTORY_CHARS



# Feature: followup-chat-and-course-quiz, Property 14: Invalid follow-up settings are rejected without echoing the value
# Validates: Requirements 4.7
_BASE_ENV = {"TELEGRAM_BOT_TOKEN": "t0ken", "TELEGRAM_ALLOWED_USER_ID": "42"}
_FOLLOWUP_VARS = {
    "FOLLOWUP_MAX_TURNS": (5, 1, 10, "followup_max_turns"),
    "FOLLOWUP_IDLE_MINUTES": (15, 1, 240, "followup_idle_minutes"),
}


@st.composite
def _followup_case(draw):
    name = draw(st.sampled_from(sorted(_FOLLOWUP_VARS)))
    default, low, high, _ = _FOLLOWUP_VARS[name]
    kind = draw(st.sampled_from(["valid", "too_low", "too_high", "not_int"]))
    if kind == "valid":
        value = str(draw(st.integers(low, high)))
    elif kind == "too_low":
        value = str(draw(st.integers(-10**9, low - 1)))
    elif kind == "too_high":
        value = str(draw(st.integers(high + 1, 10**9)))
    else:
        value = "zq" + draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz", max_size=20))
    return name, value, kind


@given(_followup_case())
def test_followup_settings_validation(case):
    from app.config import ConfigError, Settings

    name, value, kind = case
    default, low, high, attr = _FOLLOWUP_VARS[name]

    # Unset: default is used.
    assert getattr(Settings.from_env(dict(_BASE_ENV)), attr) == default

    env = {**_BASE_ENV, name: value}
    if kind == "valid":
        assert getattr(Settings.from_env(env), attr) == int(value)
        return

    with pytest.raises(ConfigError) as info:
        Settings.from_env(env)
    exc = info.value
    assert exc.variable == name
    assert name in str(exc)
    assert value not in str(exc)
    assert value not in exc.problem


# Feature: followup-chat-and-course-quiz, Property 5: A rewrite always yields a usable query
# **Validates: Requirements 3.2**
@given(
    raw=st.one_of(
        st.none(),
        st.text(),
        st.text(alphabet=" \t\n\r\"'`\u201c\u201d", max_size=30),
        st.text(min_size=300, max_size=900),
    ),
    fallback=st.text(min_size=1, max_size=900),
)
def test_clean_rewrite_always_usable(raw, fallback):
    from app.memory.history import _QUOTE_CHARS, clean_rewrite

    result = clean_rewrite(raw, fallback)
    assert result != "" and len(result) <= 300
    has_usable_line = bool(raw) and any(
        line.strip().strip(_QUOTE_CHARS).strip() for line in raw.splitlines()
    )
    if not has_usable_line:
        assert result == fallback[:300]

# Feature: followup-chat-and-course-quiz, Property 2: Stored turns are the newest turns, truncated, in a single session
# **Validates: Requirements 1.2, 3.5, 4.1, 4.3, 15.1**
_store_text = st.text(max_size=2500)


@given(
    ops=st.lists(
        st.tuples(st.booleans(), _store_text, _store_text), min_size=1, max_size=15
    ),
    max_turns=st.integers(min_value=1, max_value=10),
)
def test_stored_turns_are_newest_truncated_single_session(ops, max_turns):
    import tempfile
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.memory.history import MAX_ANSWER_CHARS
    from app.store import Store, to_local_iso

    base = datetime(2025, 1, 1, 8, 0, tzinfo=ZoneInfo("Asia/Makassar"))
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(f"{tmp}/bot.db")
        try:
            session_id: str | None = None
            model: list[tuple[str, str]] = []  # (question, original answer)
            last_iso = ""
            for i, (is_open, question, answer) in enumerate(ops):
                last_iso = to_local_iso(base + timedelta(seconds=i))
                if is_open or session_id is None:
                    session = store.open_ask_session(
                        None, question, answer, [i + 1], last_iso, max_turns
                    )
                    session_id = session.session_id
                    model = [(question, answer)]
                else:
                    assert store.append_turn(
                        session_id, question, answer, [i + 1], last_iso, max_turns
                    )
                    model.append((question, answer))

            rows = store._conn.execute("SELECT * FROM ask_session").fetchall()
            assert len(rows) == 1
            assert rows[0]["session_id"] == session_id
            assert rows[0]["last_active_at"] == last_iso

            stored = store.get_turns(session_id)
            expected = model[-max_turns:]
            assert len(stored) == min(len(model), max_turns)
            assert [t.question for t in stored] == [q for q, _ in expected]
            for turn, (_, original) in zip(stored, expected):
                assert len(turn.answer) <= MAX_ANSWER_CHARS
                assert original.startswith(turn.answer)
                assert turn.answer == original[:MAX_ANSWER_CHARS]
        finally:
            store.close()


# Feature: followup-chat-and-course-quiz, Property 3: Expiry follows the idle limit and removes the text
# **Validates: Requirements 4.4, 4.5**
@given(
    idle=st.integers(min_value=1, max_value=240),
    # Offsets in seconds around the limit, so the exact boundary is exercised.
    delta=st.one_of(
        st.integers(min_value=-120, max_value=120),
        st.integers(min_value=0, max_value=3 * 240 * 60),
    ),
    question=st.text(min_size=1, max_size=200),
    answer=st.text(min_size=1, max_size=200),
)
def test_expiry_follows_idle_limit_and_deletes_text(idle, delta, question, answer):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.memory.history import AnswerState, is_expired
    from app.store import Store, to_local_iso

    start = datetime(2025, 1, 15, 12, 0, 0, tzinfo=ZoneInfo("Asia/Makassar"))
    now = start + timedelta(minutes=idle, seconds=delta)
    expected = (now - start) > timedelta(minutes=idle)
    assert is_expired(start, now, idle) is expected

    store = Store(":memory:")
    try:
        session = store.open_ask_session(
            None, question, answer, [101], to_local_iso(start), 5
        )
        result = store.get_ask_session(now, idle)
        if expected:
            assert result is None
            assert store.expire_ask_session(now, idle) is not None
            assert store.get_turns(session.session_id) == []
            rows = store._conn.execute("SELECT COUNT(*) FROM ask_turn").fetchone()[0]
            assert rows == 0
            assert store.answer_message_state(101, now, idle) is AnswerState.ENDED
        else:
            assert result is not None and result.session_id == session.session_id
            assert len(store.get_turns(session.session_id)) == 1
    finally:
        store.close()
