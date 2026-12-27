"""LMS tools reading courses/_lms/snapshot.json, through the in-memory MCP client."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from app.ingest import IngestService
from app.lms import load_snapshot
from app.tz import LOCAL_TZ
from app.mcp_server import build_mcp_server
from app.paths import Drive

pytestmark = pytest.mark.anyio

# Wednesday 2025-06-11 10:00 WITA
NOW = datetime(2025, 6, 11, 10, 0, tzinfo=LOCAL_TZ).timestamp()
HOUR = 3600


def snapshot(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": 1,
        "timezone": "Asia/Makassar",
        "courses": [{"id": 11, "shortname": "WEB", "name": "Pemrograman Web"}],
        "schedule": [
            {"course_id": 11, "course": "Pemrograman Web", "day": 2, "day_name": "rabu",
             "start": "13:00", "end": "15:00", "room": "Lab 1"},
            {"course_id": 12, "course": "Basis Data", "day": 2, "day_name": "rabu",
             "start": "08:00", "end": "10:00", "room": ""},
            {"course_id": 12, "course": "Basis Data", "day": 3, "day_name": "kamis",
             "start": "09:00", "end": "", "room": "Online"},
        ],
        "assignments": [
            {"id": "assign:2", "course_id": 12, "course": "Basis Data", "name": "Tugas ERD",
             "deadline_ts": int(NOW + 30 * HOUR), "deadline": "2025-06-12T16:00+08:00", "url": ""},
            {"id": "assign:1", "course_id": 11, "course": "Pemrograman Web", "name": "Tugas 1",
             "deadline_ts": int(NOW + 5 * HOUR), "deadline": "2025-06-11T15:00+08:00", "url": ""},
            {"id": "assign:0", "course_id": 11, "course": "Pemrograman Web", "name": "Tugas lama",
             "deadline_ts": int(NOW - 2 * HOUR), "deadline": "2025-06-11T08:00+08:00", "url": ""},
        ],
        "materials": [
            {"key": "a", "course_id": 11, "course": "Pemrograman Web", "section": "Bab 1",
             "name": "Pengantar HTML", "type": "resource", "file_name": "slide-html.pdf",
             "mimetype": "application/pdf", "size": 1024, "time_modified": 0},
            {"key": "b", "course_id": 12, "course": "Basis Data", "section": "Bab Normalisasi",
             "name": "Modul", "type": "resource", "file_name": "modul.pdf",
             "mimetype": "application/pdf", "size": 0, "time_modified": 0},
        ],
    }
    data.update(over)
    return data


def write_snapshot(root: Path, content: str | bytes | dict[str, Any], age: float = 60) -> Path:
    folder = root / "courses" / "_lms"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "snapshot.json"
    if isinstance(content, dict):
        content = json.dumps(content)
    if isinstance(content, str):
        content = content.encode("utf-8")
    path.write_bytes(content)
    os.utime(path, (NOW - age, NOW - age))
    return path


@pytest.fixture
async def client(drive: Drive, ingest: IngestService):
    server = build_mcp_server(drive, ingest, max_extract_bytes=1024 * 1024, clock=lambda: NOW)
    async with Client(server, raise_exceptions=True) as c:
        yield c


async def call(client: Client, name: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content[0].text
    return result.structured_content


# -- lms_jadwal ------------------------------------------------------------------------


async def test_jadwal_today_sorted_by_time(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    data = await call(client, "lms_jadwal")
    assert data["status"] == "ok" and data["stale"] is False
    assert [e["start"] for e in data["schedule"]] == ["08:00", "13:00"]
    assert data["hari"] == "hari ini"
    assert data["snapshot_updated"]


async def test_jadwal_besok_week_and_day_name(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    assert (await call(client, "lms_jadwal", hari="besok"))["schedule"][0]["day_name"] == "kamis"
    week = await call(client, "lms_jadwal", hari="minggu")
    assert week["count"] == 3
    assert (await call(client, "lms_jadwal", hari="Rabu"))["count"] == 2
    assert (await call(client, "lms_jadwal", hari="hari minggu"))["count"] == 0
    empty = await call(client, "lms_jadwal", hari="senin")
    assert empty["count"] == 0 and "Tidak ada jadwal" in empty["info"]


async def test_jadwal_invalid_day(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    data = await call(client, "lms_jadwal", hari="kapan-kapan")
    assert data["status"] == "invalid" and "hari" in data["message"]


# -- lms_tugas -------------------------------------------------------------------------


async def test_tugas_pending_excludes_overdue_and_sorts(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    data = await call(client, "lms_tugas")
    assert [a["name"] for a in data["assignments"]] == ["Tugas 1", "Tugas ERD"]
    assert data["assignments"][0]["hours_left"] == 5.0
    assert all(a["overdue"] is False for a in data["assignments"])


async def test_tugas_semua_includes_overdue_and_limit(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    data = await call(client, "lms_tugas", filter="semua")
    assert [a["name"] for a in data["assignments"]] == ["Tugas lama", "Tugas 1", "Tugas ERD"]
    assert data["assignments"][0]["overdue"] is True
    limited = await call(client, "lms_tugas", filter="semua", limit=1)
    assert limited["count"] == 1 and limited["total"] == 3 and limited["truncated"] is True


async def test_tugas_empty_and_invalid_filter(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot(assignments=[]))
    assert "Tidak ada tugas" in (await call(client, "lms_tugas"))["info"]
    assert (await call(client, "lms_tugas", filter="x"))["status"] == "invalid"


async def test_tugas_skips_malformed_rows(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot(assignments=["x", {"name": "no ts"}, {"deadline_ts": "soon"}]))
    assert (await call(client, "lms_tugas"))["count"] == 0


# -- lms_cari_materi -------------------------------------------------------------------


async def test_materi_all_words_accent_and_case_insensitive(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    assert (await call(client, "lms_cari_materi", q="HTML slide"))["count"] == 1
    assert (await call(client, "lms_cari_materi", q="basis normalisasi"))["count"] == 1
    assert (await call(client, "lms_cari_materi", q="pengantar docx"))["count"] == 0
    assert (await call(client, "lms_cari_materi", q="pěngantar"))["count"] == 1
    hit = (await call(client, "lms_cari_materi", q="modul"))["materials"][0]
    assert hit["file_name"] == "modul.pdf" and "url" not in hit


async def test_materi_empty_query_and_limit(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot())
    assert (await call(client, "lms_cari_materi", q="  "))["status"] == "invalid"
    data = await call(client, "lms_cari_materi", q="pdf", limit=1)
    assert data["count"] == 1 and data["truncated"] is True


# -- lms_status and degraded snapshots -------------------------------------------------


async def test_status_ok(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot(), age=30 * 60)
    data = await call(client, "lms_status")
    assert data["status"] == "ok" and data["age_minutes"] == 30
    assert data["counts"] == {"courses": 1, "schedule": 3, "assignments": 3, "materials": 2}


async def test_missing_snapshot_is_graceful_everywhere(client: Client) -> None:
    for name, args in (("lms_jadwal", {}), ("lms_tugas", {}), ("lms_cari_materi", {"q": "x"}), ("lms_status", {})):
        data = await call(client, name, **args)
        assert data["status"] == "missing" and "belum" in data["message"]


async def test_stale_snapshot_still_returns_data_with_warning(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot(), age=5 * HOUR)
    for name, key in (("lms_jadwal", "schedule"), ("lms_tugas", "assignments")):
        data = await call(client, name)
        assert data["status"] == "stale" and data["stale"] is True
        assert "usang" in data["message"] and key in data
    status = await call(client, "lms_status")
    assert status["status"] == "stale" and status["age_minutes"] == 300


@pytest.mark.parametrize("content", ["{not json", b"\xff\xfe\x00", "[1, 2]", '"text"', ""])
async def test_corrupt_snapshot(client: Client, drive_root: Path, content: str | bytes) -> None:
    write_snapshot(drive_root, content)
    for name, args in (("lms_jadwal", {}), ("lms_tugas", {}), ("lms_cari_materi", {"q": "x"}), ("lms_status", {})):
        data = await call(client, name, **args)
        assert data["status"] == "corrupt" and "rusak" in data["message"]
        assert "schedule" not in data and "assignments" not in data


@pytest.mark.parametrize("version", [2, 0, "1", None, True])
async def test_unsupported_schema_version(client: Client, drive_root: Path, version: Any) -> None:
    write_snapshot(drive_root, snapshot(schema_version=version))
    data = await call(client, "lms_tugas")
    assert data["status"] == "unsupported" and "tidak didukung" in data["message"]


async def test_unknown_keys_and_wrong_types_are_tolerated(client: Client, drive_root: Path) -> None:
    write_snapshot(drive_root, snapshot(extra={"x": 1}, schedule="oops", materials=None))
    assert (await call(client, "lms_jadwal", hari="minggu"))["count"] == 0
    assert (await call(client, "lms_status"))["counts"]["schedule"] == 0


def test_snapshot_outside_root_via_symlink_is_not_read(tmp_path: Path, drive_root: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(snapshot()))
    folder = drive_root / "courses" / "_lms"
    folder.mkdir(parents=True)
    try:
        (folder / "snapshot.json").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not available")
    result = load_snapshot(Drive(drive_root), NOW)
    assert result.state == "missing" and result.data is None


def test_snapshot_is_a_directory(drive_root: Path) -> None:
    (drive_root / "courses" / "_lms" / "snapshot.json").mkdir(parents=True)
    assert load_snapshot(Drive(drive_root), NOW).state == "missing"
