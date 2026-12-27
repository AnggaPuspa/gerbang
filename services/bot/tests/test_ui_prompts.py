"""Property test: a reply to a known UI prompt is never captured (Property 4).

Drives the real `dispatch` with fake updates over a real Store and the real
`ui_input_handler`. Only the capture, follow-up, reopen and quiz handlers are replaced
by recorders, so a wrong route shows up as a recorded call.
"""
from __future__ import annotations

import asyncio
import tempfile
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import given, strategies as st

from app import dispatch as d
from app.store import Store
from app.ui import prompts
from app.ui.copy import PROMPT_EXPIRED
from tests.conftest import FakeClock, FakeMessage

T0 = datetime(2025, 1, 1, 8, 0, 0, tzinfo=timezone.utc)

_KIND = st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=8)
_REF = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789:_-", min_size=0, max_size=16)
_REPLY_TEXT = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 ", min_size=1, max_size=40).filter(
    lambda s: s.strip() != ""
)
_AGE = st.one_of(
    st.sampled_from([0, 1, 60, 899, 900, 901, 14 * 60 + 59, 15 * 60 + 1, 23 * 3600]),
    st.integers(min_value=0, max_value=23 * 3600),
)
_MESSAGE_ID = st.integers(min_value=1, max_value=10**6)


def _recorder(calls: list[str], name: str):
    async def _f(*_a, **_k):
        calls.append(name)

    return _f


# Feature: telegram-ui-overhaul, Property 4: A reply to a known UI prompt is never captured
# **Validates: Requirements 2.5, 14.5**
@given(
    kind=_KIND,
    ref=_REF,
    age=_AGE,
    prompt_id=_MESSAGE_ID,
    text=_REPLY_TEXT,
    registered=st.booleans(),
)
def test_reply_to_known_ui_prompt_is_never_captured(kind, ref, age, prompt_id, text, registered):
    expired = age > prompts.VALID_SECONDS
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "state" / "bot.db"))
        try:
            handler_calls: list[tuple[str, str]] = []
            route_calls: list[str] = []

            async def kind_handler(update, context, got_ref):
                handler_calls.append((kind, got_ref))

            prompts._HANDLERS.clear()
            if registered:
                prompts.register_prompt_handler(kind, kind_handler)

            prompts.put_prompt(store, prompt_id, kind, ref, T0 - timedelta(seconds=age))
            key = f"{prompts.PROMPT_PREFIX}{prompt_id}"
            assert store.get_setting(key) is not None

            message = FakeMessage(text, reply_to=prompt_id)
            bot_data = {
                "store": store,
                "settings": SimpleNamespace(followup_idle_minutes=15),
                "clock": FakeClock(T0),
                "routine_repo": None,
            }
            context = SimpleNamespace(application=SimpleNamespace(bot_data=bot_data))

            with ExitStack() as stack:
                stack.enter_context(patch.object(d.refresher, "quiz_reply_handler", _recorder(route_calls, "quiz")))
                stack.enter_context(patch.object(d.followup, "followup_handler", _recorder(route_calls, "followup")))
                stack.enter_context(patch.object(d.followup, "reopen_handler", _recorder(route_calls, "reopen")))
                stack.enter_context(patch.object(d.capture_handlers, "capture_text", _recorder(route_calls, "capture")))
                stack.enter_context(patch.object(d.capture_handlers, "capture_media", _recorder(route_calls, "capture")))
                asyncio.run(d.dispatch(SimpleNamespace(effective_message=message), context))

            # Never captured, never a follow-up or reopen, never a quiz answer.
            assert route_calls == []
            # The prompt key is gone after any reply, valid or expired.
            assert store.get_setting(key) is None
            assert prompts.get_prompt(store, prompt_id, T0) is None

            if expired or not registered:
                assert handler_calls == []
                assert [r.text for r in message.replies] == [PROMPT_EXPIRED]
            else:
                assert handler_calls == [(kind, ref)]
                assert message.replies == []
        finally:
            prompts._HANDLERS.clear()
            store.close()
