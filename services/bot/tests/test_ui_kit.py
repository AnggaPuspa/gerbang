"""Property test for app/ui/kit.py layout rules."""
from __future__ import annotations

from hypothesis import given, settings, strategies as st
from telegram import InlineKeyboardMarkup

from app.ui import kit
from tests.conftest import assert_keyboard_ok

_STYLES = [None, None, None, "success", "danger", "primary", "bogus"]
_VALID_STYLES = {None, "primary", "success", "danger"}

_ascii = st.characters(min_codepoint=33, max_codepoint=126)
_labels = st.one_of(st.text(min_size=1, max_size=20), st.text(min_size=1, max_size=30))
_data = st.one_of(
    st.text(alphabet=_ascii, min_size=1, max_size=64),
    st.text(alphabet=_ascii, min_size=0, max_size=70),
    st.text(min_size=1, max_size=70),  # may contain non-ASCII
)
# A button spec is (label, callback_data, style).
_any_spec = st.tuples(_labels, _data, st.sampled_from(_STYLES))
# Mostly well-formed buttons so a fair share of generated keyboards are valid.
_good_spec = st.tuples(
    st.text(min_size=1, max_size=20),
    st.text(alphabet=_ascii, min_size=1, max_size=64),
    st.sampled_from([None, "success", "danger"]),
)
_spec = st.one_of(_good_spec, _good_spec, _good_spec, _good_spec, _any_spec)
_layout = st.lists(st.lists(_spec, min_size=1, max_size=4), min_size=0, max_size=4)


def _oracle_ok(layout) -> bool:
    """Independent statement of the rules, computed from the raw specs."""
    primaries = 0
    for row in layout:
        if len(row) > 3:
            return False
        limit = 24 if len(row) == 1 else 20
        for label, data, style in row:
            if not (1 <= len(label) <= limit):
                return False
            if not (all(ord(c) < 128 for c in data) and 1 <= len(data.encode("utf-8")) <= 64):
                return False
            if style not in _VALID_STYLES:
                return False
            primaries += style == "primary"
    return primaries <= 1


def _build(layout):
    grid = [[kit.btn(label, data, style=style) for label, data, style in row] for row in layout]
    return kit.markup(grid)


# Feature: telegram-ui-overhaul, Property 2: Keyboards obey the layout rules
# **Validates: Requirements 11.2, 13.2, 13.6**
@settings(max_examples=300)
@given(_layout)
def test_markup_accepts_iff_layout_rules_hold(layout):
    try:
        built = _build(layout)
    except ValueError:
        accepted = False
    else:
        accepted = True
    assert accepted == _oracle_ok(layout)
    if accepted:
        assert isinstance(built, InlineKeyboardMarkup)
        assert_keyboard_ok(built)


# Feature: telegram-ui-overhaul, Property 2: Keyboards obey the layout rules
# **Validates: Requirements 11.2, 13.2, 13.6**
@settings(max_examples=100)
@given(
    st.lists(
        st.builds(
            lambda i, s: kit.btn(f"b{i}", f"d:{i}", style=s),
            st.integers(0, 99),
            st.sampled_from([None, "success", "danger"]),
        ),
        max_size=20,
    ),
    st.integers(min_value=-5, max_value=10),
)
def test_rows_never_exceeds_three(buttons, per_row):
    result = kit.rows(buttons, per_row)
    assert all(1 <= len(r) <= 3 for r in result)
    assert [b for r in result for b in r] == buttons
    if buttons:
        assert_keyboard_ok(kit.markup(result))
