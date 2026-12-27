"""Unit tests for app/capture. Validates: Requirements 4.1-4.9"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import texts
from app.capture import handlers, writer
from app.store import Store

DT = datetime(2025, 1, 10, 16, 30, tzinfo=timezone.utc)  # 2025-01-11 00:30 WITA


# ---- writer: filename / WITA ----
def test_rel_path_converts_to_wita_and_crosses_midnight():
    assert writer.build_rel_path(DT, 42) == "2025/2025-01-11-0030-tg42.md"


def test_rel_path_year_rollover_uses_wita_year():
    dt = datetime(2024, 12, 31, 17, 0, tzinfo=timezone.utc)
    assert writer.build_rel_path(dt, 1) == "2025/2025-01-01-0100-tg1.md"


def test_naive_datetime_treated_as_utc():
    assert writer.format_captured_at(datetime(2025, 1, 10, 16, 30)) == "2025-01-11T00:30:00+08:00"


# ---- classification ----
@pytest.mark.parametrize(
    "text,fwd,ents,expected",
    [
        ("hello", False, (), "text"),
        ("see https://a.com/x", False, (), "link"),
        ("www.example.com", False, (), "link"),
        ("hi", False, ("text_link",), "link"),
        ("see https://a.com", True, (), "forward"),
        ("plain", True, (), "forward"),
    ],
)
def test_classify(text, fwd, ents, expected):
    assert writer.classify(text, is_forward=fwd, entity_types=ents) == expected


def test_classify_message_forward_origin_and_caption():
    m = SimpleNamespace(text=None, caption="x https://a.com", forward_origin=object(), entities=[])
    assert writer.classify_message(m) == "forward"
    m = SimpleNamespace(text=None, caption="x https://a.com", forward_origin=None, entities=[])
    assert writer.classify_message(m) == "link"


# ---- frontmatter / content ----
def test_frontmatter_exact_keys():
    fm = writer.build_frontmatter(7, DT, "link")
    assert fm == (
        "---\nsource: telegram\ntg_message_id: 7\n"
        "captured_at: 2025-01-11T00:30:00+08:00\nkind: link\n"
        "tags: [telegram, capture]\n---\n"
    )


def test_frontmatter_rejects_unknown_kind():
    with pytest.raises(ValueError):
        writer.build_frontmatter(1, DT, "bogus")


def test_content_preserves_raw_body():
    raw = "  --- weird\n\n# not rewritten  \n\tünïcode 🚀 {x}  "
    content = writer.build_content(1, DT, "text", raw)
    assert content.startswith("---\nsource: telegram\n")
    assert content.split("---\n\n", 1)[1] == raw + "\n"


# ---- atomic_write ----
def test_atomic_write_creates_year_dir_and_no_temp_left(tmp_path):
    rel = writer.build_rel_path(DT, 5)
    final = writer.atomic_write(tmp_path, rel, "data é")
    assert open(final, "rb").read() == "data é".encode()
    assert os.listdir(tmp_path / "2025") == [os.path.basename(rel)]


def test_atomic_write_failure_leaves_no_file_or_temp(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(writer.os, "replace", boom)
    with pytest.raises(OSError):
        writer.atomic_write(tmp_path, "2025/a.md", "x")
    assert os.listdir(tmp_path / "2025") == []


def test_atomic_write_rejects_traversal(tmp_path):
    with pytest.raises(Exception):
        writer.atomic_write(tmp_path, "../evil.md", "x")


# ---- handler ----
class FakeMessage:
    def __init__(self, mid, text="hello", date=DT, **kw):
        self.message_id = mid
        self.text = text
        self.caption = kw.get("caption")
        self.date = date
        self.entities = []
        self.caption_entities = []
        self.forward_origin = None
        self.reply_to_message = None
        self.replies = []

    async def reply_text(self, text, reply_markup=None):
        self.replies.append((text, reply_markup))


def _ctx(tmp_path, store):
    settings = SimpleNamespace(notes_dir=str(tmp_path / "notes"))
    app = SimpleNamespace(bot_data={"settings": settings, "store": store})
    return SimpleNamespace(application=app)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "state" / "bot.db"))
    yield s
    s.close()


def _run(msg, ctx):
    asyncio.run(handlers.capture_handler(SimpleNamespace(effective_message=msg), ctx))


def _files(tmp_path):
    out = []
    for r, _, fs in os.walk(tmp_path / "notes"):
        out += [os.path.join(r, f) for f in fs]
    return out


def test_handler_saves_raw_and_replies_with_hapus(tmp_path, store):
    msg = FakeMessage(10, "  raw *text*  ")
    _run(msg, _ctx(tmp_path, store))
    rel = "2025/raw-text.md"
    body = (tmp_path / "notes" / rel).read_text(encoding="utf-8")
    assert body.endswith("\n\n  raw *text*  \n")
    text, markup = msg.replies[0]
    assert text == f"✅ Tersimpan: notes/{rel}"
    assert [b.callback_data for b in markup.inline_keyboard[0]] == ["un:10", "ls:", "del:10"]
    cap = store.get_capture(10)
    assert cap.rel_path == f"notes/{rel}" and cap.kind == "text"


def test_handler_duplicate_message_id_not_written_twice(tmp_path, store):
    ctx = _ctx(tmp_path, store)
    _run(FakeMessage(11, "first"), ctx)
    dup = FakeMessage(11, "second")
    _run(dup, ctx)
    files = _files(tmp_path)
    assert len(files) == 1
    assert "first" in open(files[0], encoding="utf-8").read()
    assert dup.replies[0][0].startswith("Sudah tersimpan")


def test_handler_write_failure_not_recorded(tmp_path, store, monkeypatch):
    def boom(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr(handlers, "write_unique", boom)
    msg = FakeMessage(12)
    _run(msg, _ctx(tmp_path, store))
    assert msg.replies == [(texts.CAPTURE_WRITE_FAILED, None)]
    assert store.get_capture(12) is None


def test_handler_ignores_commands_and_unsupported_reply(tmp_path, store):
    ctx = _ctx(tmp_path, store)
    cmd = FakeMessage(13, "/start")
    _run(cmd, ctx)
    assert cmd.replies == [] and store.get_capture(13) is None
    media = FakeMessage(14, None)
    asyncio.run(handlers.unsupported_handler(SimpleNamespace(effective_message=media), ctx))
    assert media.replies == [(texts.CAPTURE_UNSUPPORTED, None)]


def test_handler_caption_saved_as_text(tmp_path, store):
    msg = FakeMessage(15, None, caption="a caption")
    _run(msg, _ctx(tmp_path, store))
    assert store.get_capture(15) is not None
    assert "a caption" in open(_files(tmp_path)[0], encoding="utf-8").read()
