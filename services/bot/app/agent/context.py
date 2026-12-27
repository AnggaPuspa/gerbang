"""Chat context for the personal agent: short plain-text history in the Store."""
from __future__ import annotations

from datetime import datetime, timedelta

from app.agent import compaction, session_summary
from app.agent.guard_retry import has_guard_note, strip_guard_notes
from app.agent.trace import format_block
from app.store import Store

MAX_CHARS = 1500
KEEP_ROWS = 40
PURGE_DAYS = 7


MARKER = " [\u2026] "
TAIL_SHARE = 0.4  # of the budget; at least 500 chars at the default limit, so a closing offer survives
_SNAP = 80  # how far a cut may move to land on whitespace


def shorten(text: str, limit: int = MAX_CHARS) -> str:
    """Keep the head and the tail of an over-long message, with a marker in the middle.

    The end of a reply holds its closing offer, which the next short answer ("gas")
    refers to, so it must survive. The result is never longer than `limit`, so
    shortening an already shortened text changes nothing.
    """
    if len(text) <= limit:
        return text
    budget = limit - len(MARKER)
    tail_n = int(budget * TAIL_SHARE)
    head_n = budget - tail_n
    head, tail = text[:head_n], text[len(text) - tail_n:]
    if not text[head_n].isspace() and not head[-1].isspace():
        cut = max(head.rfind(c, head_n - _SNAP) for c in " \n\t")
        if cut > 0:
            head = head[:cut]
    if not text[len(text) - tail_n - 1].isspace() and not tail[0].isspace():
        cuts = [i for i in (tail.find(c, 0, _SNAP) for c in " \n\t") if i >= 0]
        if cuts:
            tail = tail[min(cuts):]
    return head.rstrip() + MARKER + tail.lstrip()


def recent(
    store: Store,
    now: datetime,
    turns: int,
    idle_hours: int,
    *,
    summary_ttl_hours: int = compaction.DEFAULT_TTL_HOURS,
    with_summary: bool = True,
) -> list[dict]:
    """Return stored messages, oldest first, none older than `idle_hours`.

    `turns` counts user+assistant PAIRS (AGENT_CONTEXT_TURNS), so up to
    2 * turns individual rows are returned. turns <= 0 returns [].
    Rows outside the window or the idle limit are folded into the session summary
    first; with a live summary the list starts with it (a fenced data message and a
    fixed acknowledgement), so it sits right after the system message.
    """
    if turns <= 0:
        return []
    compaction.compact(
        store, now, window_rows=2 * turns, idle_hours=idle_hours, ttl_hours=summary_ttl_hours, keep_rows=KEEP_ROWS
    )
    since = int((now - timedelta(hours=idle_hours)).timestamp())
    rows = store.agent_turns_recent(since, 2 * turns)
    # Legacy rows may hold an answer with the guard note (a claim no tool backed): drop them.
    history = [
        {"role": role, "content": content}
        for role, content, _ in rows
        if not (role == "assistant" and has_guard_note(content))
    ]
    body = compaction.read(store, now, summary_ttl_hours) if with_summary else ""
    return (session_summary.messages(body) if body else []) + history


def assistant_row(answer: str, actions: tuple[str, ...] = ()) -> str:
    """The answer (shortened, head and tail kept) followed by the session trace, which is never shortened.

    The trace is at most ~8 short lines, so the row stays bounded.
    """
    text = shorten(strip_guard_notes(answer or ""))
    block = format_block(actions)
    return f"{text}\n\n{block}" if text and block else (text or block)


def _fold(store: Store, now: datetime, incoming: int = 0) -> None:
    """Fold only rows about to be lost: past the 40-row cap or the 7-day purge.

    The configured window and idle limit are applied in ``recent`` on every read, so the
    write path needs no copy of them. The summary TTL is applied on read.
    """
    compaction.compact(
        store, now, window_rows=KEEP_ROWS, idle_hours=PURGE_DAYS * 24,
        ttl_hours=compaction.MAX_TTL_HOURS, incoming=incoming, keep_rows=KEEP_ROWS,
    )


def append(
    store: Store, user_text: str, assistant_text: str, now: datetime, actions: tuple[str, ...] = ()
) -> None:
    """Store one exchange as two rows; keep newest 40 rows.

    Each text is shortened to 1500 chars (head and tail kept). The assistant row ends
    with the session trace of the turn (``actions``) when tools ran, kept intact.
    """
    ts = int(now.timestamp())
    _fold(store, now, 2)
    store.agent_turns_add(
        [("user", shorten(user_text), ts), ("assistant", assistant_row(assistant_text, actions), ts)],
        KEEP_ROWS,
    )


def append_user(
    store: Store, user_text: str, now: datetime, actions: tuple[str, ...] = ()
) -> None:
    """Store the user message (a turn whose reply must not be kept); with a trace, add a trace-only row."""
    ts = int(now.timestamp())
    rows = [("user", shorten(user_text), ts)]
    if actions:
        rows.append(("assistant", assistant_row("", actions), ts))
    _fold(store, now, len(rows))
    store.agent_turns_add(rows, KEEP_ROWS)


def reset(store: Store) -> None:
    """New chat: delete the rows and the session summary."""
    store.agent_turns_clear()
    store.session_summary_delete()


def purge(store: Store, now: datetime) -> int:
    """Fold, then delete rows older than 7 days; drop summaries past the longest TTL."""
    _fold(store, now)
    try:
        store.session_summary_delete(int((now - timedelta(hours=compaction.MAX_TTL_HOURS)).timestamp()))
    except Exception:  # noqa: BLE001 - the summary also expires on read
        pass
    return store.agent_turns_purge(int((now - timedelta(days=PURGE_DAYS)).timestamp()))
