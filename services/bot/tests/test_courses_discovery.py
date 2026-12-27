"""Unit tests for course discovery. Validates: Requirements 7.1, 7.5, 7.6, 15.5"""
from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

from app.memory.hindsight import Fact
from app.monitor.bridge import list_course_folders
from app.study.courses import CourseFolder, load_course_list

SCHEMA = """
CREATE TABLE files (
    rel_path TEXT PRIMARY KEY, bank_id TEXT, document_id TEXT, status TEXT,
    size INTEGER, mtime_ns INTEGER, sha256 TEXT, attempts INTEGER DEFAULT 0,
    last_error TEXT, not_before REAL, queued_at REAL, synced_at REAL, updated_at REAL
)
"""

BANK = "courses"


def make_bridge(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(SCHEMA)
    for rel, bank, status in rows:
        conn.execute(
            "INSERT INTO files (rel_path, bank_id, document_id, status) VALUES (?,?,?,?)",
            (rel, bank, f"drive:{rel}", status),
        )
    conn.commit()
    conn.close()


ROWS = [
    (f"{BANK}/datamining/a.pdf", BANK, "synced"),
    (f"{BANK}/datamining/week1/b.pdf", BANK, "synced"),
    (f"{BANK}/datamining/c.pdf", BANK, "pending"),
    (f"{BANK}/datamining/gone.pdf", BANK, "deleting"),
    (f"{BANK}/Basisdata/d.pdf", BANK, "synced"),
    (f"{BANK}/root-file.pdf", BANK, "synced"),
    (f"{BANK}/onlydeleting/x.pdf", BANK, "deleting"),
    ("notes/n.md", "notes", "synced"),
]


class FakeReader:
    def __init__(self, doc_ids=(), error=None):
        self.facts = [Fact(id=f"m{i}", text=f"t{i}", document_id=d) for i, d in enumerate(doc_ids)]
        self.error = error

    async def list_memories(self, bank, limit, offset):
        if self.error:
            raise self.error
        return self.facts[offset : offset + limit]


def settings_for(path):
    return SimpleNamespace(bridge_db_path=str(path))


def test_list_course_folders_groups_and_excludes(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(db, ROWS)
    scan = list_course_folders(str(db), BANK)
    assert scan.readable
    assert scan.courses == {"datamining": (3, 2), "Basisdata": (1, 1)}


def test_load_course_list_from_bridge_sorted_and_pending_counted(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(db, ROWS)
    result = asyncio.run(load_course_list(settings_for(db), FakeReader(error=RuntimeError())))
    assert result.complete and not result.failed
    assert result.courses == (CourseFolder("Basisdata", 1, 1), CourseFolder("datamining", 3, 2))


def test_unreadable_bridge_falls_back_to_hindsight(tmp_path):
    reader = FakeReader(
        [
            f"drive:{BANK}/datamining/a.pdf",
            f"{BANK}/datamining/b.pdf",
            f"{BANK}/Basisdata/c.pdf",
            f"{BANK}/root.pdf",
        ]
    )
    result = asyncio.run(load_course_list(settings_for(tmp_path / "missing.db"), reader))
    assert not result.complete and not result.failed
    assert result.courses == (CourseFolder("Basisdata", 1, 1), CourseFolder("datamining", 2, 2))


def test_both_sources_failing_gives_empty_failed_list(tmp_path):
    reader = FakeReader(error=RuntimeError("down"))
    result = asyncio.run(load_course_list(settings_for(tmp_path / "missing.db"), reader))
    assert result.courses == ()
    assert result.failed and not result.complete


def test_no_caching_between_reads(tmp_path):
    db = tmp_path / "bridge.db"
    make_bridge(db, [(f"{BANK}/datamining/a.pdf", BANK, "synced")])
    reader = FakeReader()
    first = asyncio.run(load_course_list(settings_for(db), reader))
    assert [c.name for c in first.courses] == ["datamining"]

    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO files (rel_path, bank_id, document_id, status) VALUES (?,?,?,?)",
        (f"{BANK}/statistika/s.pdf", BANK, "d", "pending"),
    )
    conn.commit()
    conn.close()

    second = asyncio.run(load_course_list(settings_for(db), reader))
    assert [c.name for c in second.courses] == ["datamining", "statistika"]
    assert second.courses[1] == CourseFolder("statistika", 1, 0)
