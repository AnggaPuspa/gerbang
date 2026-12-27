"""Head+tail shortening of chat history rows (keeps the closing offer of a long reply)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.agent import context
from app.agent.context import MARKER, shorten
from app.store import Store

NOW = datetime(2026, 1, 5, 8, 30, tzinfo=timezone.utc)
OFFER = "Mau bantu susun outline laporan atau cek deadline lain?"


def long_text(n_words: int = 400) -> str:
    return " ".join(f"kata{i}" for i in range(n_words)) + ". " + OFFER


def test_short_and_exact_limit_unchanged():
    assert shorten("halo") == "halo"
    exact = "a" * 1500
    assert shorten(exact) == exact
    assert shorten("") == ""


def test_long_keeps_start_end_marker_and_bound():
    text = long_text()
    assert len(text) > 1500
    out = shorten(text)
    assert out.startswith("kata0 kata1")
    assert out.endswith(OFFER)
    assert MARKER in out
    assert len(out) <= 1500
    assert out.count(MARKER) == 1


def test_tail_has_at_least_500_chars():
    out = shorten("w " * 3000)
    assert len(out.split(MARKER)[1]) >= 500


def test_cuts_on_whitespace():
    out = shorten(long_text())
    head, tail = out.split(MARKER)
    assert all(w.startswith("kata") for w in head.split())
    assert head.split()[-1] in {f"kata{i}" for i in range(400)}
    assert tail.split()[0].startswith("kata")


def test_no_whitespace_text_still_bounded():
    out = shorten("x" * 5000)
    assert len(out) <= 1500 and MARKER in out


def test_unicode_safe():
    text = "ünïcödé 日本語 😀 " * 300 + OFFER
    out = shorten(text)
    assert len(out) <= 1500 and out.endswith(OFFER)
    out.encode("utf-8")


@pytest.mark.parametrize("text", [long_text(), "x" * 5000, "😀 " * 2000])
def test_idempotent(text):
    once = shorten(text)
    assert shorten(once) == once


def test_custom_limit():
    out = shorten(long_text(), limit=300)
    assert len(out) <= 300 and out.endswith(OFFER)


@pytest.mark.parametrize("who", ["user", "assistant"])
def test_append_applies_to_both_roles(who):
    store = Store(":memory:")
    long = long_text()
    if who == "user":
        context.append(store, long, "ok", NOW)
        row = context.recent(store, NOW, 1, 6)[0]
    else:
        context.append(store, "tanya", long, NOW)
        row = context.recent(store, NOW, 1, 6)[1]
    assert row["role"] == who
    assert row["content"].endswith(OFFER) and len(row["content"]) <= 1500


def test_append_user_shortens():
    store = Store(":memory:")
    context.append_user(store, long_text(), NOW)
    assert context.recent(store, NOW, 1, 6)[0]["content"].endswith(OFFER)
