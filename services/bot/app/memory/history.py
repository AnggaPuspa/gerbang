"""Pure helpers for follow-up chat history: windowing, expiry, rewrite cleanup.

No I/O here. ``Turn`` and ``AnswerState`` live in this module so
``app/store.py`` can import them without an import cycle.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

MAX_HISTORY_CHARS = 6000
MAX_ANSWER_CHARS = 1500
MAX_REWRITE_CHARS = 300

_QUOTE_CHARS = "\"'`\u201c\u201d\u2018\u2019\u00ab\u00bb"


@dataclass(frozen=True, slots=True)
class Turn:
    seq: int
    question: str
    answer: str


class AnswerState(Enum):
    ACTIVE = "active"
    ENDED = "ended"
    UNKNOWN = "unknown"


def truncate_answer(text: str, limit: int = MAX_ANSWER_CHARS) -> str:
    """Cut an answer to at most ``limit`` characters (a prefix of the original)."""
    return text[: max(limit, 0)]


def window_turns(turns: Sequence[Turn], max_turns: int) -> list[Turn]:
    """Newest ``max_turns`` turns, oldest first."""
    if max_turns <= 0:
        return []
    return list(turns[-max_turns:])


def _turn_len(turn: Turn) -> int:
    return len(turn.question) + len(turn.answer)


def budget_turns(turns: Sequence[Turn], max_chars: int = MAX_HISTORY_CHARS) -> list[Turn]:
    """Longest newest suffix whose total length fits ``max_chars``; whole turns only."""
    kept: list[Turn] = []
    total = 0
    for turn in reversed(turns):
        size = _turn_len(turn)
        if total + size > max_chars:
            break
        total += size
        kept.append(turn)
    kept.reverse()
    return kept


def is_expired(last_active_at: datetime, now: datetime, idle_minutes: int) -> bool:
    """True when ``now - last_active_at`` is strictly greater than the idle limit."""
    return now - last_active_at > timedelta(minutes=idle_minutes)


def clean_rewrite(
    raw_reply: str | None, fallback: str, limit: int = MAX_REWRITE_CHARS
) -> str:
    """First non-empty line of the reply, quotes stripped, cut to ``limit``.

    Falls back to the first ``limit`` characters of ``fallback`` when no usable line exists.
    """
    if raw_reply:
        for line in raw_reply.splitlines():
            cleaned = line.strip().strip(_QUOTE_CHARS).strip()
            if cleaned:
                return cleaned[:limit]
    return fallback[:limit]


def session_is_active(last_active_at: datetime, now: datetime, idle_minutes: int) -> bool:
    """Shared activity check: true while idle time is at most the limit (inclusive)."""
    return not is_expired(last_active_at, now, idle_minutes)
