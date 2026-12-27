"""Numbered choices for ambiguous matches.

The server is stateless: the list is rebuilt, in the same order, on every call, so a
follow-up call repeats the same ``query`` and adds ``choice`` (1-based).
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.lms_live.match import pick_choice

MAX_LIST = 10


def choice_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def select(
    items: Sequence[Any], labels: Sequence[str], choice: Any, head: str, noun: str
) -> tuple[Any | None, dict[str, Any] | None]:
    """(item, None) when decided, else (None, response asking for a number)."""
    number = choice_number(choice)
    if number is not None:
        index = pick_choice(str(number), min(len(items), MAX_LIST))
        if index is None:
            return None, {
                "status": "invalid_choice",
                "message": f"Pilihan tidak valid. Pilih nomor 1-{min(len(items), MAX_LIST)} "
                f"dan ulangi dengan kata kunci (query) yang sama.",
            }
        return items[index], None
    if len(items) == 1:
        return items[0], None
    shown = [{"number": i, "name": label} for i, label in enumerate(labels[:MAX_LIST], 1)]
    return None, {
        "status": "ambiguous",
        "message": f"{head} Tidak ada {noun} yang dibaca. Minta pengguna memilih nomor, lalu panggil "
        "lagi dengan query yang sama dan choice berisi nomor itu.",
        "choices": shown,
        "total": len(items),
    }
