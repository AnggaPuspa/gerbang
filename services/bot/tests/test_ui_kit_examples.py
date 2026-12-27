"""Example tests for app/ui/kit.py (the property test lives in test_ui_kit.py)."""

from __future__ import annotations

import pytest
from telegram.constants import InlineKeyboardButtonLimit

from app.ui import copy as ui_copy
from app.ui.kit import (
    DANGER,
    PRIMARY,
    SUCCESS,
    btn,
    copy_btn,
    markup,
    nv,
    parse_nv,
    rows,
)


def test_btn_sets_style_and_callback():
    b = btn("OK", "x:1", style=SUCCESS)
    assert b.callback_data == "x:1"
    assert b.style == SUCCESS
    assert btn("Plain", "x:2").style is None


def test_style_must_be_allowed():
    with pytest.raises(ValueError):
        btn("OK", "x:1", style="secondary")
    for style in (PRIMARY, SUCCESS, DANGER):
        btn("OK", "x:1", style=style)


def test_callback_must_be_ascii():
    with pytest.raises(ValueError):
        btn("OK", "x:é")


def test_callback_length_bounds():
    btn("OK", "a" * 64)
    with pytest.raises(ValueError):
        btn("OK", "a" * 65)
    with pytest.raises(ValueError):
        btn("OK", "")


def test_label_limit_20_in_a_row_of_two():
    ok = "a" * 20
    markup([[btn(ok, "a"), btn(ok, "b")]])
    with pytest.raises(ValueError):
        markup([[btn("a" * 21, "a"), btn("b", "b")]])


def test_label_limit_24_when_alone():
    markup([[btn("a" * 24, "a")]])
    with pytest.raises(ValueError):
        markup([[btn("a" * 25, "a")]])
    with pytest.raises(ValueError):
        btn("a" * 25, "a")


def test_empty_label_rejected():
    with pytest.raises(ValueError):
        btn("", "a")


def test_max_three_buttons_per_row():
    three = [btn("x", f"d{i}") for i in range(3)]
    markup([three])
    with pytest.raises(ValueError):
        markup([three + [btn("x", "d4")]])


def test_rows_clamps_per_row_to_three():
    buttons = [btn("x", f"d{i}") for i in range(7)]
    grid = rows(buttons, per_row=10)
    assert [len(r) for r in grid] == [3, 3, 1]
    assert [len(r) for r in rows(buttons, per_row=0)] == [1] * 7
    assert [len(r) for r in rows(buttons)] == [2, 2, 2, 1]
    markup(grid)


def test_at_most_one_primary_per_keyboard():
    markup([[btn("A", "a", style=PRIMARY), btn("B", "b", style=SUCCESS)]])
    with pytest.raises(ValueError):
        markup([[btn("A", "a", style=PRIMARY)], [btn("B", "b", style=PRIMARY)]])


def test_copy_btn_cuts_to_max_copy_text():
    limit = InlineKeyboardButtonLimit.MAX_COPY_TEXT
    b = copy_btn("📋 Salin", "x" * (limit + 50))
    assert b.copy_text is not None
    assert len(b.copy_text.text) == limit
    assert copy_btn("📋 Salin", "abc").copy_text.text == "abc"
    markup([[b]])


def test_copy_btn_rejects_empty_text():
    with pytest.raises(ValueError):
        copy_btn("📋 Salin", "")


def test_nv_roundtrip_and_limits():
    assert nv("lm", "j", "0") == "nv:lm:j:0"
    assert parse_nv("nv:lm:j:0") == ("lm", "j", "0")
    assert parse_nv("ln:t") is None
    with pytest.raises(ValueError):
        nv("é")
    with pytest.raises(ValueError):
        nv("a" * 62)
    with pytest.raises(ValueError):
        nv()
    with pytest.raises(ValueError):
        nv("a:b")


def test_shared_copy_constants():
    assert ui_copy.BACK == "« Kembali"
    assert ui_copy.MENU == "🏠 Menu"
    assert ui_copy.REFRESH == "🔄 Refresh"
    assert ui_copy.STALE_BUTTON and ui_copy.PROMPT_EXPIRED
    # Shared labels must pass the kit rules when used as buttons.
    markup([[btn(ui_copy.BACK, "nv:h"), btn(ui_copy.MENU, "nv:h")]])
