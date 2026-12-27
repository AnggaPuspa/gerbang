"""Fold chat rows into the session summary before they are dropped.

Rows leave the model's view by the active window, the idle limit, the 40-row cap and
the 7-day purge. Anything that is about to go is folded first, in id order, so the
folded rows always form a prefix and one cursor (``folded_id``) records how far the
summary has read. Folding is cheap (at most 40 rows), idempotent and best effort: it
never raises and logs only the exception type name.

The summary TTL is per item: each stored line is ``<unix seconds>|<kind: value>`` where the
time is that of the chat row the item came from. Items older than the TTL are dropped when
the summary is read or merged, so an active chat cannot keep an old item alive. Lines
without a time (written before this format) take the time of the last update.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from app.agent import session_summary as ss
from app.store import Store

log = logging.getLogger(__name__)

DEFAULT_TTL_HOURS = 72
MAX_TTL_HOURS = 720  # the upper bound of SESSION_SUMMARY_TTL_HOURS; purge never cuts earlier


def _prefix_len(rows: list[tuple[int, str, str, int]], keep: int, idle_cutoff: int) -> int:
    """How many of the oldest unfolded rows are outside the window or idle."""
    n = max(0, len(rows) - keep)
    for i, (_, _, _, ts) in enumerate(rows):
        if ts < idle_cutoff:
            n = max(n, i + 1)
    return n


def compact(
    store: Store,
    now: datetime,
    *,
    window_rows: int,
    idle_hours: int,
    ttl_hours: int = DEFAULT_TTL_HOURS,
    incoming: int = 0,
    keep_rows: int = 40,
) -> bool:
    """Fold rows that are outside the window (after ``incoming`` new rows), idle or about to be trimmed."""
    try:
        keep = max(0, min(window_rows, keep_rows) - incoming)
        saved = store.session_summary_get()
        cursor = saved[1] if saved else 0
        rows = store.agent_turns_after(cursor)
        idle_cutoff = int((now - timedelta(hours=idle_hours)).timestamp())
        n = _prefix_len(rows, keep, idle_cutoff)
        if n <= 0:
            return False
        batch = rows[:n]
        ttl_cutoff = int((now - timedelta(hours=ttl_hours)).timestamp())
        stamps: dict[str, int] = {}
        fresh: list[str] = []
        for _, role, content, ts in reversed(batch):  # newest row first
            if ts < ttl_cutoff:
                continue
            for item in ss.extract([(role, content)]):
                stamps[item] = max(stamps.get(item, 0), ts)
                fresh.append(item)
        previous = []
        for item, ts in _decode(saved, ttl_cutoff) if saved else []:
            stamps[item] = max(stamps.get(item, 0), ts)
            previous.append(item)
        merged = ss.merge(previous, fresh)
        stamp = int(now.timestamp()) if fresh else (saved[2] if saved else int(now.timestamp()))
        if merged:
            body = "\n".join(f"{stamps[i]}|{i}" for i in merged)
            store.session_summary_set(body, batch[-1][0], stamp)
        else:
            store.session_summary_delete()
        return True
    except Exception as exc:  # noqa: BLE001 - compaction must never break a turn
        log.warning("session summary compaction failed: %s", type(exc).__name__)
        return False


def _decode(saved: tuple[str, int, int], cutoff: int) -> list[tuple[str, int]]:
    """(item, time) pairs of a stored summary, dropping items older than ``cutoff``."""
    out: list[tuple[str, int]] = []
    for line in saved[0].splitlines():
        head, sep, item = line.partition("|")
        ts, text = (int(head), item) if sep and head.isdigit() else (saved[2], line)
        if ts >= cutoff and ss.parse(text):
            out.append((text, ts))
    return out


def read(store: Store, now: datetime, ttl_hours: int = DEFAULT_TTL_HOURS) -> str:
    """The summary items still within the TTL, one per line ("" when none; then it is deleted)."""
    try:
        saved = store.session_summary_get()
        if saved is None:
            return ""
        cutoff = int((now - timedelta(hours=ttl_hours)).timestamp())
        items = [text for text, _ in _decode(saved, cutoff)]
        if not items:
            store.session_summary_delete()
            return ""
        return "\n".join(items)
    except Exception as exc:  # noqa: BLE001
        log.warning("session summary read failed: %s", type(exc).__name__)
        return ""
