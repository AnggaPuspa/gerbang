"""Property tests for the capture confirmation, delete flow and reaction (spec task 3.2).

**Validates: Requirements 3.1, 3.3, 3.4, 3.5, 3.7**
"""
from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

from hypothesis import given, settings
from hypothesis import strategies as st
from telegram import ReactionTypeEmoji
from telegram.constants import ReactionEmoji
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut

from app.capture import delete as d
from app.capture.handlers import deliver_outcome, render_outcome
from app.capture.service import ST_SAVED, CaptureOutcome
from app.store import CAPTURE_KINDS, Store
from app.ui import capture_ui, copy
from tests.conftest import assert_keyboard_ok
from tests.test_ui_capture_examples import ReactBot, Query

PBT = settings(max_examples=100, deadline=None)

# Restricted alphabets: no control characters, no runs of unusual whitespace and no
# invisible characters, so normalize_text/one_line never strip what the test expects.
# Angle brackets and ampersands are kept on purpose to exercise HTML escaping.
NAME_ALPHABET = "abcXYZ019-_.<>&"
PREVIEW_ALPHABET = "abcdef XYZ019<>&.,"

names = st.text(alphabet=NAME_ALPHABET, min_size=1, max_size=30)
previews = st.text(alphabet=PREVIEW_ALPHABET, max_size=400)
message_ids = st.integers(min_value=1, max_value=10**9)

_TAG = re.compile(r"</?code>|<blockquote expandable>|</blockquote>")


# --------------------------------------------------------------------- Property 5


# Feature: telegram-ui-overhaul, Property 5: Confirmation shape
@PBT
@given(
    kind=st.sampled_from(["text", "forward", "voice", "link", "photo"]),
    name=names,
    folder=st.sampled_from(["", "2025/", "2025/01/"]),
    preview=previews,
    notice=st.one_of(st.none(), previews),
    message_id=message_ids,
)
def test_confirmation_shape(kind, name, folder, preview, notice, message_id):
    path = f"notes/{folder}{name}"
    outcome = CaptureOutcome(ST_SAVED, kind=kind, path=path, preview=preview, notice=notice)
    text, mode, markup = render_outcome(outcome, message_id)

    assert mode == "HTML"
    first, *rest = text.split("\n")

    # exactly one line before the keyboard: icon, "tersimpan", basename in <code>
    assert "tersimpan" in first.lower()
    assert first.endswith(f"<code>{_escape(name)}</code>")
    assert "/" not in _TAG.sub("", first) and "notes" not in first
    assert "blockquote" not in first

    # at most one collapsed quote, only for media kinds, never nested
    if kind in ("text", "forward"):
        assert rest == [] and "blockquote" not in text
    else:
        assert len(rest) <= 1
        assert text.count("<blockquote") == text.count("</blockquote>") <= 1
        if rest:
            (quote,) = rest
            assert quote.startswith("<blockquote expandable>") and quote.endswith("</blockquote>")
            inner = quote[len("<blockquote expandable>") : -len("</blockquote>")]
            assert "<blockquote" not in inner and "</blockquote" not in inner
            assert 0 < len(inner) <= capture_ui.PREVIEW_MAX

    # no unescaped < or > from user text: after removing our own tags none are left
    assert "<" not in _TAG.sub("", text) and ">" not in _TAG.sub("", text)
    assert text.count("<code>") == text.count("</code>") == 1

    # keyboard: Undo, 5 Terakhir, Hapus in one row, then the copy row
    assert_keyboard_ok(markup)
    row1, row2 = markup.inline_keyboard
    assert [b.text for b in row1] == [copy.UNDO, copy.LAST_FIVE, copy.DELETE]
    assert [b.callback_data for b in row1] == [
        f"un:{message_id}",
        "ls:",
        f"del:{message_id}",
    ]
    assert len(row2) == 1 and row2[0].copy_text.text == path


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------- Property 6

_NOW = "2025-01-11T{h:02d}:{m:02d}:00+08:00"


def _stamp(minute: int) -> str:
    return _NOW.format(h=minute // 60, m=minute % 60)


captures = st.lists(
    st.tuples(
        message_ids,
        st.integers(min_value=0, max_value=1439),  # minute of the day
        st.sampled_from(CAPTURE_KINDS),
        previews,
        st.booleans(),  # already deleted before the tap
    ),
    min_size=1,
    max_size=5,
    unique_by=(lambda t: t[0], lambda t: t[1]),
)


def _tap(store, notes_dir, data, fn):
    app = SimpleNamespace(bot_data={"settings": SimpleNamespace(notes_dir=notes_dir), "store": store})
    query = Query(data)
    asyncio.run(fn(SimpleNamespace(callback_query=query), SimpleNamespace(application=app)))
    return query


def _snapshot(store, files):
    return (
        {mid: p.exists() for mid, p in files.items()},
        {mid: store.get_capture(mid).deleted_at for mid in files},
    )


# Feature: telegram-ui-overhaul, Property 6: Deletion needs confirmation
@PBT
@given(
    rows=captures,
    pick=st.integers(min_value=0, max_value=4),
    action=st.sampled_from(["del", "dy", "dn", "un"]),
    ask_first=st.booleans(),
)
def test_deletion_needs_confirmation(rows, pick, action, ask_first):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(str(Path(tmp) / "state" / "bot.db"))
        try:
            notes = Path(tmp) / "notes"
            files: dict[int, Path] = {}
            for mid, minute, kind, preview, _gone in rows:
                rel = f"2025/2025-01-11-{minute:04d}-tg{mid}.md"
                path = notes / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x", encoding="utf-8")
                store.insert_capture(mid, f"notes/{rel}", kind, preview, _stamp(minute))
                files[mid] = path

            target_row = rows[pick % len(rows)]
            target = target_row[0]
            # A del/dy/dn button only exists on a live note; un may be stale.
            for mid, _minute, _kind, _preview, gone in rows:
                if gone and (action == "un" or mid != target):
                    files[mid].unlink()
                    store.mark_deleted(mid, "2025-01-12T00:00:00+08:00")

            live = [r for r in rows if store.get_capture(r[0]).deleted_at is None]
            latest = max(live, key=lambda r: (r[1], r[0]))[0] if live else None
            before = _snapshot(store, files)
            notes_dir = str(notes)

            if action == "del":
                q = _tap(store, notes_dir, f"del:{target}", d.delete_callback)
                assert _snapshot(store, files) == before  # nothing deleted
                (text, kw) = q.edits[0]
                markup = kw["reply_markup"]
                assert_keyboard_ok(markup)
                (row,) = markup.inline_keyboard
                assert [b.callback_data for b in row] == [f"dn:{target}", f"dy:{target}"]
                assert len(q.answers) == 1

            elif action == "dy":
                if ask_first:
                    _tap(store, notes_dir, f"del:{target}", d.delete_callback)
                    assert _snapshot(store, files) == before
                q = _tap(store, notes_dir, f"dy:{target}", d.delete_flow_callback)
                assert not files[target].exists()
                assert store.get_capture(target).deleted_at is not None
                after_files, after_marks = _snapshot(store, files)
                for mid in files:  # every other note is untouched
                    if mid != target:
                        assert after_files[mid] == before[0][mid]
                        assert after_marks[mid] == before[1][mid]
                assert len(q.answers) == 1 and len(q.edits) == 1
                assert "reply_markup" not in q.edits[0][1]

            elif action == "dn":
                if ask_first:
                    _tap(store, notes_dir, f"del:{target}", d.delete_callback)
                q = _tap(store, notes_dir, f"dn:{target}", d.delete_flow_callback)
                assert _snapshot(store, files) == before  # file kept, still not deleted
                assert files[target].exists()
                (text, kw) = q.edits[0]
                capture = store.get_capture(target)
                assert text == capture_ui.confirmation_text(
                    capture.kind, capture.rel_path, capture.preview
                )
                assert kw["parse_mode"] == "HTML"
                assert [b.callback_data for b in kw["reply_markup"].inline_keyboard[0]] == [
                    f"un:{target}",
                    "ls:",
                    f"del:{target}",
                ]
                assert len(q.answers) == 1

            else:  # un
                q = _tap(store, notes_dir, f"un:{target}", d.delete_flow_callback)
                assert len(q.answers) == 1
                if target == latest:
                    assert not files[target].exists()
                    assert store.get_capture(target).deleted_at is not None
                    after_files, after_marks = _snapshot(store, files)
                    for mid in files:
                        if mid != target:
                            assert after_files[mid] == before[0][mid]
                            assert after_marks[mid] == before[1][mid]
                    assert len(q.edits) == 1 and "reply_markup" not in q.edits[0][1]
                else:
                    assert _snapshot(store, files) == before
                    assert q.edits == []
                    assert q.answers[0][0]  # a short notice, not a silent answer
        finally:
            store.close()


# --------------------------------------------------------------------- Property 7


class _Fail:
    """Named exception factories, so a failing example prints something readable."""

    def __init__(self, name, make):
        self.name, self.make = name, make

    def __repr__(self):
        return self.name


FAILURES = [
    _Fail("Exception", lambda m: Exception(m)),
    _Fail("RuntimeError", lambda m: RuntimeError(m)),
    _Fail("ValueError", lambda m: ValueError(m)),
    _Fail("TypeError", lambda m: TypeError(m)),
    _Fail("KeyError", lambda m: KeyError(m)),
    _Fail("OSError", lambda m: OSError(m)),
    _Fail("TimeoutError", lambda m: TimeoutError(m)),
    _Fail("TelegramError", lambda m: TelegramError(m)),
    _Fail("BadRequest", lambda m: BadRequest(m)),
    _Fail("Forbidden", lambda m: Forbidden(m)),
    _Fail("NetworkError", lambda m: NetworkError(m)),
    _Fail("TimedOut", lambda m: TimedOut(m)),
    _Fail("RetryAfter", lambda m: RetryAfter(1)),
]


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _deliver(bot, outcome, message_id, progress_id):
    return asyncio.run(
        deliver_outcome(
            bot,
            10,
            message_id,
            outcome,
            progress_message_id=progress_id,
            reply_to_message_id=message_id,
        )
    )


# Feature: telegram-ui-overhaul, Property 7: Reaction failures are isolated
@PBT
@given(
    failure=st.sampled_from(FAILURES),
    kind=st.sampled_from(["text", "forward", "voice", "link", "photo"]),
    name=names,
    preview=previews,
    message_id=message_ids,
    progress_id=st.one_of(st.none(), st.integers(min_value=1, max_value=10**9)),
    secret=st.text(alphabet="SECRETtoken0123456789", min_size=8, max_size=20),
)
def test_reaction_failures_are_isolated(failure, kind, name, preview, message_id, progress_id, secret):
    outcome = CaptureOutcome(
        ST_SAVED, kind=kind, path=f"notes/2025/{name}", preview=preview
    )
    ok, bad = ReactBot(), ReactBot(error=failure.make(secret))

    handler = _Capture()
    logger = logging.getLogger("app.ui.capture_ui")
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    try:
        sent_ok = _deliver(ok, outcome, message_id, progress_id)
        sent_bad = _deliver(bad, outcome, message_id, progress_id)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    # the saved outcome and the confirmation reply are identical
    assert sent_bad == sent_ok and sent_bad is not None
    assert [n for n, _ in bad.calls] == [n for n, _ in ok.calls]
    for (_n1, a), (_n2, b) in zip(ok.calls, bad.calls):
        assert a["text"] == b["text"]
        assert a.get("parse_mode") == b.get("parse_mode")
        assert a["reply_markup"].to_dict() == b["reply_markup"].to_dict()

    # the reaction is attempted once with the allowed emoji, success or not
    allowed = {e.value for e in ReactionEmoji}
    for bot in (ok, bad):
        ((chat, mid, reaction),) = bot.reactions
        assert (chat, mid) == (10, message_id)
        assert len(reaction) == 1 and isinstance(reaction[0], ReactionTypeEmoji)
        assert reaction[0].emoji == capture_ui.REACT_SAVED and reaction[0].emoji in allowed

    # only the exception type is logged, never its message
    logged = " ".join(handler.lines)
    assert type(bad.error).__name__ in logged
    assert secret not in logged
