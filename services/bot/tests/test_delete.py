"""Unit tests for app/capture/delete.py. Validates: Requirements 5.1-5.7"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import texts
from app.capture import delete as d
from app.capture.handlers import PREVIEW_LEN
from app.store import Store

REL = "2025/2025-01-11-0030-tg1.md"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "state" / "bot.db"))
    notes = tmp_path / "notes"
    notes.mkdir()
    yield store, notes
    store.close()


def _add(store, notes, mid, rel=REL, write=True, preview="p", at="2025-01-11T00:30:00+08:00"):
    if write:
        p = notes / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    store.insert_capture(mid, f"notes/{rel}", "text", preview, at)


def _ctx(store, notes):
    settings = SimpleNamespace(notes_dir=str(notes))
    app = SimpleNamespace(bot_data={"settings": settings, "store": store})
    return SimpleNamespace(application=app)


class Msg:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)


class Query:
    def __init__(self, data):
        self.data = data
        self.answers = []
        self.edits = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, **kw):
        self.edits.append((text, kw))


# ---- delete_capture ----
def test_delete_removes_file_and_marks_row(env):
    store, notes = env
    _add(store, notes, 1)
    r = d.delete_capture(store, str(notes), 1)
    assert r.status is d.DeleteStatus.DELETED and r.file_existed
    assert r.rel_path == f"notes/{REL}"
    assert not (notes / REL).exists()
    assert store.get_capture(1).deleted_at is not None


def test_delete_missing_file_still_marks_deleted(env):
    store, notes = env
    _add(store, notes, 1, write=False)
    r = d.delete_capture(store, str(notes), 1)
    assert r.status is d.DeleteStatus.DELETED and not r.file_existed
    assert store.get_capture(1).deleted_at is not None


def test_delete_twice_is_already_gone(env):
    store, notes = env
    _add(store, notes, 1)
    d.delete_capture(store, str(notes), 1)
    assert d.delete_capture(store, str(notes), 1).status is d.DeleteStatus.ALREADY_GONE


def test_delete_unknown_id_not_found(env):
    store, notes = env
    assert d.delete_capture(store, str(notes), 999).status is d.DeleteStatus.NOT_FOUND


@pytest.mark.parametrize(
    "rel",
    ["../outside.md", "/etc/passwd", "a\\b.md", "2025/../../x.md", "a\x00b.md"],
)
def test_unsafe_rel_path_fails_and_keeps_row(env, tmp_path, rel):
    store, notes = env
    outside = tmp_path / "outside.md"
    outside.write_text("keep")
    store.insert_capture(1, f"notes/{rel}", "text", "p", "2025-01-11T00:30:00+08:00")
    r = d.delete_capture(store, str(notes), 1)
    assert r.status is d.DeleteStatus.FAILED
    assert outside.exists()
    assert store.get_capture(1).deleted_at is None


def test_rel_path_without_notes_prefix_fails(env):
    store, notes = env
    store.insert_capture(1, "other/a.md", "text", "p", "2025-01-11T00:30:00+08:00")
    assert d.delete_capture(store, str(notes), 1).status is d.DeleteStatus.FAILED
    assert store.get_capture(1).deleted_at is None


def test_directory_target_is_not_deleted(env):
    store, notes = env
    (notes / "2025" / "dir.md").mkdir(parents=True)
    store.insert_capture(1, "notes/2025/dir.md", "text", "p", "2025-01-11T00:30:00+08:00")
    r = d.delete_capture(store, str(notes), 1)
    assert r.status is d.DeleteStatus.FAILED
    assert (notes / "2025" / "dir.md").is_dir()
    assert store.get_capture(1).deleted_at is None


def test_symlink_target_is_not_followed(env, tmp_path):
    store, notes = env
    target = tmp_path / "secret.md"
    target.write_text("keep")
    (notes / "2025").mkdir()
    try:
        os.symlink(target, notes / "2025" / "l.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    store.insert_capture(1, "notes/2025/l.md", "text", "p", "2025-01-11T00:30:00+08:00")
    assert d.delete_capture(store, str(notes), 1).status is d.DeleteStatus.FAILED
    assert target.exists()


def test_delete_uses_given_now_in_wita(env):
    store, notes = env
    _add(store, notes, 1)
    d.delete_capture(store, str(notes), 1, now=datetime(2025, 1, 11, 0, 0, tzinfo=timezone.utc))
    assert store.get_capture(1).deleted_at == "2025-01-11T08:00:00+08:00"


# ---- callback ----
def _cb(env, data, fn=None):
    store, notes = env
    q = Query(data)
    fn = fn or (d.delete_callback if data.startswith("del:") else d.delete_flow_callback)
    asyncio.run(fn(SimpleNamespace(callback_query=q), _ctx(store, notes)))
    return q


def test_del_callback_only_asks_for_confirmation(env):
    store, notes = env
    _add(store, notes, 1)
    q = _cb(env, "del:1")
    assert q.edits[0][0] == "Hapus catatan ini?"
    assert [b.callback_data for b in q.edits[0][1]["reply_markup"].inline_keyboard[0]] == ["dn:1", "dy:1"]
    assert (notes / REL).exists() and store.get_capture(1).deleted_at is None
    assert len(q.answers) == 1
def test_callback_edits_message_without_button(env):
    store, notes = env
    _add(store, notes, 1)
    q = _cb(env, "dy:1")
    assert q.edits == [(texts.DELETE_DONE.format(path=f"notes/{REL}"), {})]
    assert "reply_markup" not in q.edits[0][1]
    assert not (notes / REL).exists()


def test_callback_already_deleted_text(env):
    store, notes = env
    _add(store, notes, 1)
    _cb(env, "dy:1")
    q = _cb(env, "dy:1")
    assert q.edits[0][0] == texts.DELETE_ALREADY_GONE.format(path=f"notes/{REL}")


def test_callback_unknown_id(env):
    q = _cb(env, "del:77")
    assert q.edits[0][0] == texts.DELETE_NOT_FOUND


def test_callback_failure_alerts_and_does_not_edit(env):
    store, notes = env
    store.insert_capture(1, "notes/../x.md", "text", "p", "2025-01-11T00:30:00+08:00")
    q = _cb(env, "dy:1")
    assert q.edits == [] and q.answers == [(texts.DELETE_FAILED, True)]


@pytest.mark.parametrize("data", ["del:", "del:abc", "del:-1", "del:1; x", "other:1", "del:١"])
def test_callback_bad_data_ignored(env, data):
    store, notes = env
    _add(store, notes, 1)
    q = _cb(env, data)
    assert q.edits == [] and (notes / REL).exists()


# ---- /undo ----
def _undo(env):
    store, notes = env
    m = Msg()
    asyncio.run(d.undo_handler(SimpleNamespace(effective_message=m), _ctx(store, notes)))
    return m.replies


def test_undo_without_captures(env):
    assert _undo(env) == [texts.UNDO_NOTHING]


def test_undo_deletes_latest_non_deleted(env):
    store, notes = env
    _add(store, notes, 1, "2025/a.md", at="2025-01-11T00:30:00+08:00")
    _add(store, notes, 2, "2025/b.md", at="2025-01-11T01:30:00+08:00")
    assert _undo(env) == [texts.UNDO_DONE.format(path="notes/2025/b.md")]
    assert not (notes / "2025/b.md").exists() and (notes / "2025/a.md").exists()
    assert _undo(env) == [texts.UNDO_DONE.format(path="notes/2025/a.md")]
    assert _undo(env) == [texts.UNDO_NOTHING]


def test_undo_failure_replies_delete_failed(env):
    store, notes = env
    store.insert_capture(1, "notes/../x.md", "text", "p", "2025-01-11T00:30:00+08:00")
    assert _undo(env) == [texts.DELETE_FAILED]


# ---- /last ----
def _last(env):
    store, notes = env
    m = Msg()
    asyncio.run(d.last_handler(SimpleNamespace(effective_message=m), _ctx(store, notes)))
    return m.replies[0]


def test_last_empty(env):
    assert _last(env) == texts.LAST_EMPTY


def test_last_max_five_newest_first_skips_deleted(env):
    store, notes = env
    for i in range(1, 8):
        _add(store, notes, i, f"2025/f{i}.md", at=f"2025-01-11T0{i}:00:00+08:00", preview=f"pv{i}")
    d.delete_capture(store, str(notes), 7)
    out = _last(env)
    assert out.startswith(texts.LAST_HEADER)
    assert out.count(" WITA") == 5
    assert "f7.md" not in out and "f1.md" not in out
    assert out.index("f6.md") < out.index("f5.md") < out.index("f2.md")
    assert "1. 2025-01-11 06:00 WITA" in out


def test_last_formats_time_in_wita_and_preview(env):
    store, notes = env
    long = "line1\n\n  line2 " + "z" * 500
    _add(store, notes, 1, at="2025-01-10T16:30:00+00:00", preview=long)
    out = _last(env)
    assert "2025-01-11 00:30 WITA" in out
    assert f"notes/{REL}" in out
    assert "line1 line2 zzz" in out
    preview_line = out.splitlines()[-1].strip()
    assert "\n" not in preview_line and len(preview_line) <= PREVIEW_LEN
