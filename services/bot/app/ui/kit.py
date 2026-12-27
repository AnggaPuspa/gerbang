"""Inline keyboard kit.

This module is the only place that sets ``InlineKeyboardButton.style`` and the
place where the layout rules are enforced. Every violation raises
``ValueError`` so builders and tests catch it early.

Rules:
- at most 3 buttons per row;
- a label is at most 20 characters, or at most 24 when it is alone in its row;
- ``callback_data`` is ASCII and 1 to 64 bytes;
- ``style`` is one of PRIMARY, SUCCESS, DANGER or None;
- a keyboard has at most one PRIMARY button (checked by ``markup``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from telegram import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import InlineKeyboardButtonLimit

PRIMARY = "primary"
SUCCESS = "success"
DANGER = "danger"
STYLES = frozenset({PRIMARY, SUCCESS, DANGER})

MAX_PER_ROW = 3
MAX_LABEL = 20
MAX_LABEL_ALONE = 24
MAX_CALLBACK_BYTES = InlineKeyboardButtonLimit.MAX_CALLBACK_DATA  # 64
NV_PREFIX = "nv:"


def _check_label(text: str, limit: int = MAX_LABEL_ALONE) -> None:
    if not isinstance(text, str) or not text:
        raise ValueError("button label must be a non-empty string")
    if len(text) > limit:
        raise ValueError(f"button label longer than {limit} characters")


def _check_style(style: str | None) -> None:
    if style is not None and style not in STYLES:
        raise ValueError("unknown button style")


def _check_callback(data: str) -> None:
    if not isinstance(data, str) or not data:
        raise ValueError("callback_data must be a non-empty string")
    if not data.isascii():
        raise ValueError("callback_data must be ASCII")
    if len(data.encode("ascii")) > MAX_CALLBACK_BYTES:
        raise ValueError(f"callback_data longer than {MAX_CALLBACK_BYTES} bytes")


def btn(text: str, data: str, *, style: str | None = None) -> InlineKeyboardButton:
    """Callback button. The label limit (20, or 24 alone) is checked per row."""
    _check_label(text)
    _check_callback(data)
    _check_style(style)
    if style is None:
        return InlineKeyboardButton(text, callback_data=data)
    return InlineKeyboardButton(text, callback_data=data, style=style)


def copy_btn(text: str, copy: str) -> InlineKeyboardButton:
    """Button that copies ``copy`` to the clipboard, cut to MAX_COPY_TEXT."""
    _check_label(text)
    if not isinstance(copy, str) or not copy:
        raise ValueError("copy text must be a non-empty string")
    cut = copy[: InlineKeyboardButtonLimit.MAX_COPY_TEXT]
    return InlineKeyboardButton(text, copy_text=CopyTextButton(text=cut))


def rows(
    buttons: Sequence[InlineKeyboardButton], per_row: int = 2
) -> list[list[InlineKeyboardButton]]:
    """Split buttons into rows of ``per_row`` (clamped to 1..3)."""
    n = max(1, min(MAX_PER_ROW, int(per_row)))
    items = list(buttons)
    return [items[i : i + n] for i in range(0, len(items), n)]


def _check_row(row: Sequence[InlineKeyboardButton]) -> None:
    if len(row) > MAX_PER_ROW:
        raise ValueError(f"more than {MAX_PER_ROW} buttons in a row")
    limit = MAX_LABEL_ALONE if len(row) == 1 else MAX_LABEL
    for button in row:
        _check_label(button.text, limit)
        _check_style(getattr(button, "style", None))
        if button.callback_data is not None:
            _check_callback(button.callback_data)
        elif button.copy_text is None:
            raise ValueError("button needs callback_data or copy_text")


def markup(keyboard: Iterable[Sequence[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    """Validate a whole keyboard and wrap it in ``InlineKeyboardMarkup``."""
    grid = [list(row) for row in keyboard]
    primaries = 0
    for row in grid:
        _check_row(row)
        primaries += sum(1 for b in row if getattr(b, "style", None) == PRIMARY)
    if primaries > 1:
        raise ValueError("more than one primary button in a keyboard")
    return InlineKeyboardMarkup(grid)


def nv(*parts: str) -> str:
    """Build ``nv:<part>:<part>...`` callback data (ASCII, at most 64 bytes)."""
    if not parts:
        raise ValueError("nv needs at least one part")
    for part in parts:
        if ":" in part:
            raise ValueError("nv part must not contain ':'")
    data = NV_PREFIX + ":".join(parts)
    _check_callback(data)
    return data


def parse_nv(data: str) -> tuple[str, ...] | None:
    """Inverse of ``nv``. Returns None when ``data`` is not an ``nv:`` string."""
    if not isinstance(data, str) or not data.startswith(NV_PREFIX):
        return None
    return tuple(data[len(NV_PREFIX) :].split(":"))
