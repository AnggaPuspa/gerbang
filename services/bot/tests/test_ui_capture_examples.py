"""Example tests for the capture confirmation, delete flow and reaction (spec task 3.1).

**Validates: Requirements 3.1-3.7**
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from telegram import ReactionTypeEmoji

from app import texts
from app.capture import delete as d
from app.capture.handlers import deliver_outcome, render_outcome
from app.capture.service import ST_ALREADY, ST_ERROR, ST_SAVED, CaptureOutcome
from app.store import Store
from app.ui import capture_ui, copy
from tests.conftest import FakeBot, assert_keyboard_ok

REL = "2025/2025-01-11-0030-tg1.md"
VAULT = f"notes/{REL}"
AT = "2025-01-11T00:30:00+08:00"


# ------------------------------------------------------------------ pure text


@pytest.mark.parametrize(
    "kind,head",
    [
        ("text", "✅ Tersimpan"),
        ("forward", "✅ Tersimpan"),
        ("voice", "🎙 Voice tersimpan"),
        ("link", "🔗 Link tersimpan"),
        ("photo", "🖼 Foto tersimpan"),
    ],
)
def test_first_line_is_icon_word_and_file_name_only(kind, head):
    text = capture_ui.confirmation_text(kind, VAULT, None)
    assert text == f"{head} · <code>2025-01-11-0030-tg1.md</code>"
    assert "notes" not in text


@pytest.mark.parametrize("kind", ["text", "forward"])
def test_text_and_forward_have_one_line_even_with_a_preview(kind):
    text = capture_ui.confirmation_text(kind, VAULT, "isi catatan")
    assert "\n" not in text and "blockquote" not in text


@pytest.mark.parametrize("kind", ["voice", "link", "photo"])
def test_media_adds_one_expandable_quote_with_escaped_preview(kind):
    text = capture_ui.confirmation_text(kind, VAULT, "a <b> & c")
    first, quote = text.split("\n")
    assert "<code>" in first
    assert quote == "<blockquote expandable>a &lt;b&gt; &amp; c</blockquote>"
    assert text.count("<blockquote") == 1


@pytest.mark.parametrize("kind", ["voice", "link", "photo"])
def test_media_without_preview_has_the_line_only(kind):
    assert "\n" not in capture_ui.confirmation_text(kind, VAULT, "")
    assert "\n" not in capture_ui.confirmation_text(kind, VAULT, None)


def test_preview_is_cut_to_300_even_after_escaping():
    text = capture_ui.confirmation_text("voice", VAULT, "&" * 1000)
    quote = text.split("\n")[1]
    inner = quote[len("<blockquote expandable>") : -len("</blockquote>")]
    assert 0 < len(inner) <= 300
    assert "&amp;" in inner and not inner.rstrip("…").endswith("&am")


def test_file_name_is_escaped_and_reduced_to_the_basename():
    text = capture_ui.confirmation_text("text", "a/b\\c<d>.md", None)
    assert text.endswith("<code>c&lt;d&gt;.md</code>")


# ------------------------------------------------------------------- keyboard


def test_confirmation_markup_rows():
    markup = capture_ui.confirmation_markup(7, VAULT)
    assert_keyboard_ok(markup)
    row1, row2 = markup.inline_keyboard
    assert [b.text for b in row1] == [copy.UNDO, copy.LAST_FIVE, copy.DELETE]
    assert [b.callback_data for b in row1] == ["un:7", "ls:", "del:7"]
    assert [getattr(b, "style", None) for b in row1] == [None, None, "danger"]
    assert len(row2) == 1 and row2[0].text == "📋 Salin Path"
    assert row2[0].copy_text.text == VAULT


def test_delete_confirm_markup_puts_the_safe_option_left():
    markup = capture_ui.delete_confirm_markup(7)
    assert_keyboard_ok(markup)
    (row,) = markup.inline_keyboard
    assert [(b.text, b.callback_data) for b in row] == [
        ("Batal", "dn:7"),
        ("Ya, hapus", "dy:7"),
    ]
    assert [getattr(b, "style", None) for b in row] == [None, "danger"]


# ------------------------------------------------------------ render / deliver


def _saved(kind="text", preview="", notice=None):
    return CaptureOutcome(ST_SAVED, kind=kind, path=VAULT, preview=preview, notice=notice)


def test_render_saved_text_uses_the_confirmation():
    text, mode, markup = render_outcome(_saved(), 1)
    assert mode == "HTML"
    assert text == capture_ui.confirmation_text("text", VAULT)
    assert markup.inline_keyboard[0][2].callback_data == "del:1"


def test_render_media_prefers_the_notice_as_preview():
    text, _mode, _markup = render_outcome(
        _saved("photo", preview="deskripsi", notice="Isi gambar nggak bisa dibaca."), 2
    )
    assert "Isi gambar nggak bisa dibaca." in text and "deskripsi" not in text
    assert text.startswith("🖼 Foto tersimpan")


def test_render_already_saved_keeps_the_new_hapus_flow_and_deleted_has_none():
    live = CaptureOutcome(ST_ALREADY, kind="text", path=VAULT, message="Sudah.")
    _t, mode, markup = render_outcome(live, 3)
    assert mode is None and markup.inline_keyboard[0][2].callback_data == "del:3"
    gone = CaptureOutcome(ST_ALREADY, kind="text", path=VAULT, message="Sudah.", deleted=True)
    assert render_outcome(gone, 3)[2] is None


def test_render_failure_has_no_confirmation_keyboard():
    _t, _mode, markup = render_outcome(CaptureOutcome(ST_ERROR, message="x"), 4)
    assert markup is None


class ReactBot(FakeBot):
    """FakeBot that records set_message_reaction and can be made to fail."""

    def __init__(self, error: Exception | None = None) -> None:
        super().__init__()
        self.error = error
        self.reactions: list[tuple[int, int, Any]] = []

    async def set_message_reaction(self, chat_id, message_id, reaction=None, **kw):
        self.reactions.append((chat_id, message_id, reaction))
        if self.error is not None:
            raise self.error
        return True


def test_saved_outcome_reacts_on_the_original_message():
    bot = ReactBot()
    sent = asyncio.run(deliver_outcome(bot, 10, 55, _saved(), reply_to_message_id=55))
    assert sent is not None
    ((chat, mid, reaction),) = bot.reactions
    assert (chat, mid) == (10, 55)
    assert [r.emoji for r in reaction] == [capture_ui.REACT_SAVED]
    assert isinstance(reaction[0], ReactionTypeEmoji)


def test_reaction_failure_does_not_change_the_result():
    ok, bad = ReactBot(), ReactBot(error=RuntimeError("nope"))
    a = asyncio.run(deliver_outcome(ok, 10, 55, _saved(), reply_to_message_id=55))
    b = asyncio.run(deliver_outcome(bad, 10, 55, _saved(), reply_to_message_id=55))
    assert a is not None and b is not None
    assert ok.calls[0][1]["text"] == bad.calls[0][1]["text"]
    assert len(bad.reactions) == 1


def test_no_reaction_for_failures_or_already_saved():
    bot = ReactBot()
    asyncio.run(deliver_outcome(bot, 10, 5, CaptureOutcome(ST_ERROR, message="x")))
    asyncio.run(
        deliver_outcome(bot, 10, 5, CaptureOutcome(ST_ALREADY, path=VAULT, message="Sudah."))
    )
    assert bot.reactions == []


def test_react_never_raises_and_logs_only_the_type(caplog):
    bot = ReactBot(error=ValueError("secret text 12345"))
    with caplog.at_level("INFO"):
        assert asyncio.run(capture_ui.react(bot, 1, 2, capture_ui.REACT_WORKING)) is False
    assert "ValueError" in caplog.text and "secret" not in caplog.text
    assert asyncio.run(capture_ui.react(object(), 1, 2, "x")) is False  # no such method


def test_reaction_constants():
    assert capture_ui.REACT_SAVED == "✍" and capture_ui.REACT_WORKING == "👀"


# ---------------------------------------------------------------- delete flow


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "state" / "bot.db"))
    notes = tmp_path / "notes"
    notes.mkdir()
    yield store, notes
    store.close()


def _add(store, notes, mid, *, kind="text", preview="p", at=AT, rel=None):
    rel = rel or f"2025/2025-01-11-0030-tg{mid}.md"
    path = notes / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    store.insert_capture(mid, f"notes/{rel}", kind, preview, at)
    return path


class Msg:
    def __init__(self):
        self.replies: list[tuple[str, dict]] = []

    async def reply_text(self, text, **kw):
        self.replies.append((text, kw))


class Query:
    def __init__(self, data):
        self.data = data
        self.message = Msg()
        self.answers: list[tuple[str | None, bool]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, **kw):
        self.edits.append((text, kw))


def _tap(env, data, fn):
    store, notes = env
    settings = SimpleNamespace(notes_dir=str(notes))
    app = SimpleNamespace(bot_data={"settings": settings, "store": store})
    q = Query(data)
    asyncio.run(fn(SimpleNamespace(callback_query=q), SimpleNamespace(application=app)))
    return q


def test_patterns_match_only_their_own_data():
    import re

    assert re.match(d.DELETE_CALLBACK_PATTERN, "del:12")
    assert not re.match(d.DELETE_CALLBACK_PATTERN, "dy:12")
    for data in ("dy:1", "dn:1", "un:1"):
        assert re.match(d.DELETE_FLOW_PATTERN, data)
    assert not re.match(d.DELETE_FLOW_PATTERN, "del:1")
    assert re.match(d.LAST_PATTERN, "ls:") and not re.match(d.LAST_PATTERN, "ls:1")


def test_del_asks_and_deletes_nothing(env):
    store, notes = env
    path = _add(store, notes, 1)
    q = _tap(env, "del:1", d.delete_callback)
    text, kw = q.edits[0]
    assert text == "Hapus catatan ini?"
    assert [b.callback_data for b in kw["reply_markup"].inline_keyboard[0]] == ["dn:1", "dy:1"]
    assert path.exists() and store.get_capture(1).deleted_at is None
    assert len(q.answers) == 1


def test_dn_restores_the_confirmation_from_the_store(env):
    store, notes = env
    _add(store, notes, 1, kind="voice", preview="isi suara")
    q = _tap(env, "dn:1", d.delete_flow_callback)
    text, kw = q.edits[0]
    assert text == capture_ui.confirmation_text(
        "voice", "notes/2025/2025-01-11-0030-tg1.md", "isi suara"
    )
    assert kw["parse_mode"] == "HTML"
    assert kw["reply_markup"].inline_keyboard[0][2].callback_data == "del:1"
    assert len(q.answers) == 1 and store.get_capture(1).deleted_at is None


def test_dy_deletes_and_shows_the_existing_text_without_keyboard(env):
    store, notes = env
    path = _add(store, notes, 1)
    q = _tap(env, "dy:1", d.delete_flow_callback)
    assert q.edits == [(texts.DELETE_DONE.format(path="notes/2025/2025-01-11-0030-tg1.md"), {})]
    assert not path.exists() and store.get_capture(1).deleted_at is not None
    assert len(q.answers) == 1
    again = _tap(env, "dy:1", d.delete_flow_callback)
    assert again.edits[0][0].startswith("Catatan sudah terhapus")


def test_undo_deletes_only_the_latest_capture(env):
    store, notes = env
    old = _add(store, notes, 1, at="2025-01-11T00:30:00+08:00")
    new = _add(store, notes, 2, at="2025-01-11T01:30:00+08:00")
    stale = _tap(env, "un:1", d.delete_flow_callback)
    assert stale.edits == [] and stale.answers == [("bukan catatan terbaru lagi", False)]
    assert old.exists() and store.get_capture(1).deleted_at is None
    q = _tap(env, "un:2", d.delete_flow_callback)
    assert len(q.edits) == 1 and "reply_markup" not in q.edits[0][1]
    assert q.edits[0][0] == copy.CAPTURE_UNDONE.format(path="notes/2025/2025-01-11-0030-tg2.md")
    assert not new.exists() and q.answers == [(None, False)]
    # the older note is the latest now
    q2 = _tap(env, "un:1", d.delete_flow_callback)
    assert not old.exists() and len(q2.edits) == 1


def test_undo_with_no_captures_is_a_notice(env):
    q = _tap(env, "un:9", d.delete_flow_callback)
    assert q.edits == [] and q.answers == [("bukan catatan terbaru lagi", False)]


def test_dn_on_missing_or_deleted_capture_changes_nothing(env):
    store, notes = env
    q = _tap(env, "dn:5", d.delete_flow_callback)
    assert q.edits == [] and len(q.answers) == 1 and q.answers[0][0]
    _add(store, notes, 6)
    _tap(env, "dy:6", d.delete_flow_callback)
    q = _tap(env, "dn:6", d.delete_flow_callback)
    assert q.edits == [] and len(q.answers) == 1 and q.answers[0][0]


def test_bad_callback_data_answers_once_and_changes_nothing(env):
    store, notes = env
    path = _add(store, notes, 1)
    for data in ("dy:", "dy:x", "dn:-1", "zz:1", "un:1; x"):
        q = _tap(env, data, d.delete_flow_callback)
        assert q.edits == [] and len(q.answers) == 1
    assert path.exists()


def test_ls_sends_a_new_message_and_leaves_the_confirmation(env):
    store, notes = env
    _add(store, notes, 1, preview="catatan satu")
    q = _tap(env, "ls:", d.last_callback)
    assert q.edits == [] and len(q.answers) == 1
    ((text, _kw),) = q.message.replies
    assert text == d.format_last(store.last_captures(5)) and "catatan satu" in text


def test_ls_with_no_notes_sends_the_empty_text(env):
    q = _tap(env, "ls:", d.last_callback)
    assert q.message.replies[0][0] == texts.LAST_EMPTY


def test_edit_failure_is_swallowed(env):
    store, notes = env
    _add(store, notes, 1)

    class Boom(Query):
        async def edit_message_text(self, text, **kw):
            raise RuntimeError("message is not modified")

    settings = SimpleNamespace(notes_dir=str(notes))
    app = SimpleNamespace(bot_data={"settings": settings, "store": store})
    q = Boom("dy:1")
    asyncio.run(d.delete_flow_callback(SimpleNamespace(callback_query=q), SimpleNamespace(application=app)))
    assert len(q.answers) == 1 and store.get_capture(1).deleted_at is not None
