"""Hindsight sync docs: determinism, idempotency, snapshot schema, '_' exclusion."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone

from app.lms.docs import (
    FILE_JADWAL,
    FILE_MATKUL,
    FILE_SNAPSHOT,
    FILE_TUGAS,
    SNAPSHOT_SCHEMA_VERSION,
    LmsDocsWriter,
    build_snapshot,
    render_all,
    sync_docs,
)
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, Course, Material, ScheduleEntry
from app.lms.store import LmsStore
from app.memory.hindsight import Fact
from app.monitor.bridge import list_course_folders
from app.study.courses import load_course_list
from app.study.refresher import load_candidates
from tests.test_courses_discovery import BANK, FakeReader, make_bridge, settings_for

DEADLINE = int(datetime(2025, 6, 15, 23, 59, tzinfo=LOCAL_TZ).astimezone(timezone.utc).timestamp())


def make_store() -> LmsStore:
    s = LmsStore(":memory:")
    s.replace_courses([Course(2, "WEB", "Pemrograman Web"), Course(1, "BD", "Basis Data")])
    s.replace_schedule(
        [
            ScheduleEntry(2, "Pemrograman Web", 2, "13:00", "15:00", "Lab 1"),
            ScheduleEntry(1, "Basis Data", 0, "08:00", "10:00", "Ruang A"),
        ]
    )
    s.replace_assignments(
        [
            Assignment("assign:9", 2, "Pemrograman Web", "Tugas 2", DEADLINE + 86400),
            Assignment("assign:5", 1, "Basis Data", "Tugas 1", DEADLINE),
        ]
    )
    s.upsert_materials(
        [Material("1:7:/a.pdf", 1, "Basis Data", "Bab 1", "Slide", "resource", "a.pdf",
                  "https://lms.example/f/a.pdf", 10, "application/pdf", 5)],
        100, baseline=True,
    )  # fmt: skip
    return s


def test_render_is_deterministic_sorted_and_absolute():
    docs = render_all(make_store())
    assert docs[FILE_JADWAL].index("## Senin") < docs[FILE_JADWAL].index("## Rabu")
    assert "- 08:00-10:00 WITA: Basis Data, Ruang A" in docs[FILE_JADWAL]
    assert docs[FILE_MATKUL].index("## Basis Data") < docs[FILE_MATKUL].index("## Pemrograman Web")
    tugas = docs[FILE_TUGAS]
    assert tugas.index("Tugas 1") < tugas.index("Tugas 2")
    assert "Minggu, 15 Juni 2025 23:59 WITA" in tugas
    for text in docs.values():
        assert "besok" not in text.lower() and "hari ini" not in text.lower()
    assert render_all(make_store()) == docs


def test_empty_store_renders_placeholders():
    docs = render_all(LmsStore(":memory:"))
    assert "Tidak ada tugas" in docs[FILE_TUGAS]
    assert "Belum ada jadwal" in docs[FILE_JADWAL]
    assert json.loads(docs[FILE_SNAPSHOT])["assignments"] == []


def test_snapshot_schema_and_no_secrets():
    snap = build_snapshot(make_store())
    assert snap["schema_version"] == SNAPSHOT_SCHEMA_VERSION == 1
    assert set(snap) == {"schema_version", "timezone", "courses", "schedule", "assignments", "materials"}
    assert snap["timezone"] == "Asia/Makassar"
    assert [c["name"] for c in snap["courses"]] == ["Basis Data", "Pemrograman Web"]
    assert set(snap["courses"][0]) == {"id", "shortname", "name"}
    assert set(snap["schedule"][0]) == {
        "course_id", "course", "day", "day_name", "start", "end", "room", "teacher"
    }  # fmt: skip
    a = snap["assignments"][0]
    assert set(a) == {"id", "course_id", "course", "name", "deadline_ts", "deadline", "url"}
    assert a["deadline"] == "2025-06-15T23:59+08:00"
    m = snap["materials"][0]
    assert set(m) == {
        "key", "course_id", "course", "section", "name", "type", "file_name",
        "mimetype", "size", "time_modified",
    }  # fmt: skip
    assert "lms.example" not in json.dumps(snap)


def test_sync_docs_idempotent_and_updates_on_change(tmp_path):
    store = make_store()
    root = str(tmp_path)
    assert sorted(sync_docs(store, root)) == sorted([FILE_JADWAL, FILE_MATKUL, FILE_TUGAS, FILE_SNAPSHOT])
    before = {n: (tmp_path / n).stat().st_ino for n in os.listdir(root)}
    assert sync_docs(store, root) == []  # nothing rewritten
    assert {n: (tmp_path / n).stat().st_ino for n in os.listdir(root)} == before
    assert sorted(os.listdir(root)) == sorted([FILE_JADWAL, FILE_MATKUL, FILE_TUGAS, FILE_SNAPSHOT])
    store.replace_assignments([])
    changed = sync_docs(store, root)
    assert sorted(changed) == [FILE_SNAPSHOT, FILE_TUGAS]
    assert "Tidak ada tugas" in (tmp_path / FILE_TUGAS).read_text(encoding="utf-8")


def test_unchanged_snapshot_mtime_is_refreshed(tmp_path):
    store = make_store()
    sync_docs(store, str(tmp_path))
    snap = tmp_path / FILE_SNAPSHOT
    os.utime(snap, (1_000_000, 1_000_000))
    sync_docs(store, str(tmp_path))
    assert snap.stat().st_mtime > 1_000_000
    os.utime(tmp_path / FILE_JADWAL, (1_000_000, 1_000_000))
    sync_docs(store, str(tmp_path))
    assert (tmp_path / FILE_JADWAL).stat().st_mtime == 1_000_000  # md untouched


def test_missing_dir_and_symlink_are_safe(tmp_path):
    store = make_store()
    asyncio.run(LmsDocsWriter(store, str(tmp_path / "nope"))())  # no raise
    assert not (tmp_path / "nope").exists()
    target = tmp_path / "secret.txt"
    target.write_text("keep", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    (root / FILE_JADWAL).symlink_to(target)
    asyncio.run(LmsDocsWriter(store, str(root))())  # refuses the symlink, no raise
    assert target.read_text(encoding="utf-8") == "keep"


def test_listener_hook_writes_after_sync(tmp_path):
    store = make_store()
    asyncio.run(LmsDocsWriter(store, str(tmp_path))())
    assert (tmp_path / FILE_SNAPSHOT).is_file()


def test_underscore_folders_excluded_from_courses(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(
        db,
        [
            (f"{BANK}/_lms/jadwal.md", BANK, "synced"),
            (f"{BANK}/_materi/web/a.pdf", BANK, "synced"),
            (f"{BANK}/datamining/a.md", BANK, "synced"),
        ],
    )
    assert list_course_folders(str(db), BANK).courses == {"datamining": (1, 1)}


def test_underscore_excluded_from_hindsight_derived_names_and_pool():
    reader = FakeReader(["drive:courses/_lms/jadwal.md", "drive:courses/web/a.md"])
    facts = asyncio.run(load_candidates(reader, BANK))
    assert [f.document_id for f in facts] == ["drive:courses/web/a.md"]
    broken = FakeReader(["drive:courses/_lms/jadwal.md", "drive:courses/web/a.md"])
    result = asyncio.run(
        load_course_list(settings_for("/nonexistent/bridge.db"), broken)
    )
    assert [c.name for c in result.courses] == ["web"]
    assert isinstance(Fact(id="x", text="t"), Fact)


def test_sync_run_triggers_docs_listener(tmp_path):
    from tests.lms_helpers import FakeMoodle
    from tests.test_lms_notify_sync import NOW, Sink, build

    sync, store = build(FakeMoodle(), Sink(), NOW)
    sync.listeners.append(LmsDocsWriter(store, str(tmp_path)))
    asyncio.run(sync.run_once())
    snap = json.loads((tmp_path / FILE_SNAPSHOT).read_text(encoding="utf-8"))
    assert len(snap["courses"]) == 2 and len(snap["assignments"]) == 2
    before = (tmp_path / FILE_TUGAS).stat().st_ino
    asyncio.run(sync.run_once())
    assert (tmp_path / FILE_TUGAS).stat().st_ino == before
