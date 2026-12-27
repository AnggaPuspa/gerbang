"""Contextual note names through the real filesystem and store."""
from __future__ import annotations

import asyncio
import os
import re
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agent.tools_notes import build_note_tools, save_agent_note
from app.capture.delete import DeleteStatus, delete_capture
from app.capture.service import ST_ALREADY, ST_SAVED, CaptureService
from app.capture import writer
from app.capture.writer import note_slug_rel, write_unique
from app.store import Store

WHEN = datetime(2026, 3, 4, 5, 6, tzinfo=timezone.utc)
SETTINGS = SimpleNamespace(
    capture_audio_max_seconds=600,
    capture_audio_max_bytes=1,
    capture_image_max_bytes=1,
    capture_link_max_chars=4000,
)
BAD = re.compile(r"tg\d|\d{4}-\d{2}-\d{2}|\d{4}\.md$")


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "bot.db"))
    notes = tmp_path / "notes"
    notes.mkdir()
    svc = CaptureService(store, str(notes), SETTINGS, None, None, None, None, None)
    yield SimpleNamespace(store=store, notes=notes, svc=svc)
    store.close()


def run(coro):
    return asyncio.run(coro)


def test_contextual_name_and_frontmatter(env):
    out = run(env.svc.save_text(181, "Ide fitur preview file Telegram", WHEN))
    assert out.status == ST_SAVED
    assert out.path == "notes/2026/ide-fitur-preview-file-telegram.md"
    assert not BAD.search(os.path.basename(out.path))
    body = (env.notes / "2026" / "ide-fitur-preview-file-telegram.md").read_text()
    assert "tg_message_id: 181\n" in body
    assert "captured_at: 2026-03-04T13:06:00+08:00\n" in body
    assert env.store.get_capture(181).rel_path == out.path


def test_same_title_gets_suffixes_and_nothing_is_overwritten(env):
    paths = [run(env.svc.save_text(i, f"isi {i}", WHEN, title="Daftar belanja kabel HDMI")).path for i in (1, 2, 3)]
    assert [os.path.basename(p) for p in paths] == [
        "daftar-belanja-kabel-hdmi.md", "daftar-belanja-kabel-hdmi-2.md", "daftar-belanja-kabel-hdmi-3.md",
    ]
    for i, p in zip((1, 2, 3), paths):
        assert f"isi {i}" in (env.notes / p.removeprefix("notes/")).read_text()


def test_title_hint_wins_and_empty_falls_back(env):
    assert run(env.svc.save_text(5, "apa saja", WHEN, title="Ringkasan kuliah statistika")).path.endswith("/ringkasan-kuliah-statistika.md")
    assert run(env.svc.save_text(6, "!!! ???", WHEN)).path.endswith("/catatan.md")


def test_concurrent_writes_never_clobber(tmp_path):
    results: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker(i):
        barrier.wait()
        rel = write_unique(str(tmp_path), "2026/rapat.md", f"isi {i}")
        with lock:
            results.append(rel)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(set(results)) == 8
    contents = {(tmp_path / r).read_text() for r in results}
    assert contents == {f"isi {i}" for i in range(8)}
    assert not [f for f in os.listdir(tmp_path / "2026") if f.endswith(".tmp")]


def test_link_failure_falls_back_to_exclusive_create(tmp_path, monkeypatch):
    def nolink(*a, **k):
        raise OSError(1, "not permitted")

    monkeypatch.setattr(writer.os, "link", nolink)
    assert write_unique(str(tmp_path), "2026/a.md", "one") == "2026/a.md"
    assert write_unique(str(tmp_path), "2026/a.md", "two") == "2026/a-2.md"
    assert (tmp_path / "2026/a.md").read_text() == "one"
    assert (tmp_path / "2026/a-2.md").read_text() == "two"
    assert sorted(os.listdir(tmp_path / "2026")) == ["a-2.md", "a.md"]


def test_idempotent_redelivery_keeps_first_name(env):
    first = run(env.svc.save_text(9, "catatan pertama", WHEN))
    again = run(env.svc.save_text(9, "catatan pertama", WHEN))
    assert again.status == ST_ALREADY and again.path == first.path
    assert len(os.listdir(env.notes / "2026")) == 1


def test_insert_failure_removes_final_file(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db")

    monkeypatch.setattr(env.store, "insert_capture", boom)
    out = run(env.svc.save_text(10, "gagal simpan", WHEN))
    assert out.status != ST_SAVED
    assert os.listdir(env.notes / "2026") == []


def test_delete_uses_stored_path_new_and_old_style(env):
    out = run(env.svc.save_text(11, "hapus ini", WHEN))
    assert delete_capture(env.store, str(env.notes), 11).status is DeleteStatus.DELETED
    assert not (env.notes / out.path.removeprefix("notes/")).exists()
    old = env.notes / "2025"
    old.mkdir()
    (old / "2025-01-11-0030-tg1.md").write_text("lama")
    env.store.insert_capture(1, "notes/2025/2025-01-11-0030-tg1.md", "text", "lama", "2025-01-11T00:30:00+08:00")
    assert delete_capture(env.store, str(env.notes), 1).status is DeleteStatus.DELETED
    assert not (old / "2025-01-11-0030-tg1.md").exists()


def test_agent_note_title_and_synthetic_id_in_frontmatter(env):
    bot_data = {"capture_service": env.svc, "store": env.store}
    out = run(save_agent_note(bot_data, "beli kabel HDMI dua meter", WHEN, "Daftar belanja kabel HDMI"))
    assert out.path == "notes/2026/daftar-belanja-kabel-hdmi.md"
    body = (env.notes / "2026" / "daftar-belanja-kabel-hdmi.md").read_text()
    assert "source: agent\n" in body and "tg_message_id: " in body
    out2 = run(save_agent_note(bot_data, "beli kabel HDMI dua meter", WHEN))
    assert out2.path == "notes/2026/beli-kabel-hdmi-dua-meter.md"
    (t,) = build_note_tools()
    assert "title" in t.schema["properties"] and t.schema["required"] == ["text"]


def test_note_slug_rel_uses_wita_year():
    assert note_slug_rel(datetime(2025, 12, 31, 20, 0, tzinfo=timezone.utc), "x") == "2026/x.md"
