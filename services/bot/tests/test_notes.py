"""Property tests for note rendering (Property 12)."""
from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timedelta, timezone

from hypothesis import given, settings, strategies as st

from app.capture.notes import NoteBody, note_rel, note_slug, render_note
from app.capture.writer import (
    CAPTURE_KINDS,
    KIND_FORWARD,
    KIND_TEXT,
    KIND_VOICE,
    format_captured_at,
)
from app.security import safe_path

_ROOT = tempfile.mkdtemp(prefix="notes-root-")
_LINE_BREAKS = "\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
_PATH_RE = re.compile(r"^\d{4}/[a-z0-9]+(?:-[a-z0-9]+)*\.md$")

# Nasty text: markdown rules, quotes, newlines, frontmatter fences.
_nasty = st.one_of(
    st.text(max_size=80),
    st.sampled_from(["---", "a\n---\nkind: text", '"q"\r\nx: y', "\u2028x\u2029y\x85"]),
)
_opt = st.one_of(st.none(), _nasty)
_status = st.one_of(st.none(), st.sampled_from(["ok", "partial", "failed", "cleaned", "raw"]))

_bodies = st.builds(
    NoteBody,
    text=_nasty,
    urls=st.lists(st.sampled_from(["https://a.example/x", "http://b.example"]), max_size=2).map(tuple),
    title=_opt,
    source_url=_opt,
    fetch_status=_status,
    fail_reason=_opt,
    meta_description=_opt,
    summary=_opt,
    excerpt=_opt,
    cleaned=_opt,
    raw_transcript=_opt,
    transcript_status=_status,
    duration_s=st.one_of(st.none(), st.integers(-5, 100000)),
    description=_opt,
    visible_text=_opt,
    extraction_status=_status,
)
_times = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.sampled_from(
        [timezone.utc, timezone(timedelta(hours=8)), timezone(timedelta(hours=-5))]
    ),
)


def _frontmatter(note: str) -> dict[str, str]:
    lines = note.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(": ")
        assert sep and re.fullmatch(r"[a-z_]+", key), line
        assert not any(c in value for c in _LINE_BREAKS)
        fields[key] = value
    return fields


@settings(max_examples=200, deadline=None)
@given(
    kind=st.sampled_from(CAPTURE_KINDS),
    message_id=st.integers(1, 2**40),
    captured_at=_times,
    body=_bodies,
)
def test_note_renders_parses_back_and_stays_in_vault(kind, message_id, captured_at, body):
    """**Validates: Requirements 1.1, 1.2, 2.1, 4.2, 30.5**"""
    rel = note_rel(captured_at, note_slug(kind, body))
    assert _PATH_RE.match(rel)
    safe_path(_ROOT, rel)  # must not raise
    assert not re.search(r"tg\d|\d{4}-\d{2}-\d{2}|\d{4}-\d{2}-\d{2}", rel.split("/", 1)[1])

    note = render_note(kind, message_id, captured_at, body)
    fm = _frontmatter(note)
    assert fm["source"] == "telegram"
    assert fm["tg_message_id"] == str(message_id)
    assert fm["captured_at"] == format_captured_at(captured_at)
    assert fm["kind"] == kind
    # Quoted extras are valid JSON strings on one line.
    for key in ("title", "source_url", "fetch_status", "transcript_status", "extraction_status"):
        if key in fm:
            assert isinstance(json.loads(fm[key]), str)

    # the user's own text is kept unchanged.
    if kind in (KIND_TEXT, KIND_FORWARD):
        assert note.endswith("\n---\n\n" + body.text + "\n")
    elif kind != KIND_VOICE:
        assert body.text in note
    elif body.raw_transcript:
        assert body.raw_transcript in note


@settings(max_examples=50, deadline=None)
@given(kind=st.sampled_from(CAPTURE_KINDS), a=_bodies, b=_bodies, captured_at=_times)
def test_path_stays_safe_for_any_provider_output(kind, a, b, captured_at):
    """**Validates: Requirements 1.1, 30.5**"""
    for body in (a, b):
        rel = note_rel(captured_at, note_slug(kind, body))
        safe_path(_ROOT, rel)
        assert _PATH_RE.match(rel)


# --- Property 17: untrusted text never produces markup ------------------------
import html as _html
from datetime import time as _time

from app.capture.cleaning import fit_confirmation
from app.capture.handlers import render_outcome
from app.capture.service import ST_SAVED, CaptureOutcome
from app.routines.model import BankScope, Routine, ScheduleSpec
from app.routines.ui import render_list, render_routine_card
from app.telegram_format import escape_html

_TAG_RE = re.compile(r"</?([A-Za-z][^<>]*)>")
_markup_text = st.one_of(
    st.text(max_size=80),
    st.sampled_from(
        ["<script>x</script>", "<b>hi", "</i><a href='x'>l</a>", "a & b < c > d", "&lt;b&gt;"]
    ),
    st.text(alphabet="<>&/abi= \"'", max_size=40),
)


def _only_own_tags(markup: str) -> bool:
    return all(m.group(1) in ("b", "i", "code") for m in _TAG_RE.finditer(markup))


@settings(max_examples=100, deadline=None)
@given(text=_markup_text)
def test_escape_roundtrip_has_no_angle_brackets(text):
    """**Validates: Requirements 6.5, 13.6, 30.6**"""
    escaped = escape_html(text)
    assert "<" not in escaped and ">" not in escaped
    assert _html.unescape(escaped) == text


@settings(max_examples=100, deadline=None)
@given(label=_markup_text, preview=_markup_text, path=_markup_text)
def test_capture_confirmation_has_no_markup(label, preview, path):
    """**Validates: Requirements 6.5, 13.6, 30.6**"""
    out = fit_confirmation("", label, preview, path)
    assert "<" not in out and ">" not in out
    outcome = CaptureOutcome(
        status=ST_SAVED, label=label or "x", preview=preview, path=path
    )
    text, _mode, _markup = render_outcome(outcome, 1)
    # The confirmation now uses HTML: only the bot's own tags, never user text as markup.
    assert all(
        m.group(1) in ("code", "blockquote expandable", "blockquote")
        for m in _TAG_RE.finditer(text)
    )
    stripped = _TAG_RE.sub("", text)
    assert "<" not in stripped and ">" not in stripped


@settings(max_examples=100, deadline=None)
@given(name=_markup_text, purpose=_markup_text)
def test_routine_card_and_list_only_bot_tags(name, purpose):
    """**Validates: Requirements 6.5, 13.6, 30.6**"""
    now = datetime(2025, 1, 1, 8, 0, tzinfo=timezone.utc)
    routine = Routine(
        id=1,
        name=name or "n",
        kind="reminder",
        schedule=ScheduleSpec(kind="daily", tz="UTC", time=_time(9, 0)),
        purpose=purpose,
        scope=BankScope("none"),
        status="active",
        next_run_at=now + timedelta(hours=1),
    )
    card, _ = render_routine_card(routine, now)
    listing, _ = render_list([routine], now)
    assert _only_own_tags(card)
    assert _only_own_tags(listing)
