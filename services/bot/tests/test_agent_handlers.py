"""Property tests for the agent keyboards (app/agent/handlers.py)."""
from __future__ import annotations

import string

from hypothesis import given, settings
from hypothesis import strategies as st

from app.agent import copy
from app.agent.handlers import answer_keyboard, confirm_keyboard
from tests.conftest import assert_keyboard_ok

GROUPS = ["memory", "lms", "routine", "mcp", "note"]
TOKEN_ALPHABET = string.ascii_letters + string.digits + "_-"

used_st = st.frozensets(st.sampled_from(GROUPS))
token_st = st.text(alphabet=TOKEN_ALPHABET, min_size=16, max_size=16)


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def _check_common(markup):
    assert_keyboard_ok(markup)
    buttons = _buttons(markup)
    primaries = [b for b in buttons if getattr(b, "style", None) == "primary"]
    assert len(primaries) <= 1
    for row in markup.inline_keyboard:
        assert 1 <= len(row) <= 3
        limit = 24 if len(row) == 1 else 20
        for b in row:
            assert 1 <= len(b.text) <= limit
    for b in buttons:
        assert b.callback_data is not None
        assert b.callback_data.isascii()
        assert 1 <= len(b.callback_data.encode("ascii")) <= 64


# Feature: personal-agent, Property 2: Keyboards obey the layout rules (agent keyboards)
# **Validates: Requirements 12.3, 11.1**
@settings(max_examples=100, deadline=None)
@given(used=used_st, photo=st.booleans(), token=token_st)
def test_agent_keyboards_obey_layout_rules(used, photo, token):
    answer = answer_keyboard(used, photo=photo)
    _check_common(answer)
    buttons = _buttons(answer)
    callbacks = [b.callback_data for b in buttons]
    labels = [b.text for b in buttons]

    # save button: ag:s with the label for text or photo answers
    save = [b for b in buttons if b.callback_data == "ag:s"]
    assert len(save) == 1
    assert save[0].text == (copy.BTN_SAVE_NOTE if photo else copy.BTN_SAVE_MEMORY)
    assert "ag:new" in callbacks

    # LMS / routine buttons appear exactly when their group was used (text answers)
    if photo:
        assert "ag:lms" not in callbacks and "ag:rt" not in callbacks
    else:
        assert ("ag:lms" in callbacks) == ("lms" in used)
        assert (copy.BTN_OPEN_LMS in labels) == ("lms" in used)
        assert ("ag:rt" in callbacks) == ("routine" in used)
        assert (copy.BTN_MANAGE_ROUTINE in labels) == ("routine" in used)

    confirm = confirm_keyboard(token)
    _check_common(confirm)
    row = confirm.inline_keyboard[0]
    assert len(confirm.inline_keyboard) == 1 and len(row) == 2
    assert row[0].text == copy.BTN_CANCEL and row[0].callback_data == f"ag:n:{token}"
    assert row[1].text == copy.BTN_CONFIRM and row[1].callback_data == f"ag:y:{token}"
