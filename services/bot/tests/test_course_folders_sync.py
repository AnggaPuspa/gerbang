"""Semester course folders: ensurer, LMS sync hook, rollover, upload paths, legacy safety."""
import asyncio
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from app.agent.lms_detail_save import target_folder
from app.agent.mcp_client import McpResult, McpUnavailable
from app.agent.tools_upload import build_upload_tools, clean_folder
from app.drive.reader import DriveReader
from app.lms import commands
from app.lms.client import MoodleClient
from app.lms.course_plan import plan_courses
from app.lms.materials import course_dir, target_rel_path
from app.lms.models import Course
from app.lms.schedule_source import PayloadScheduleSource
from app.lms.store import LmsStore
from app.lms.sync import STATUS_OK, LmsSync, SyncResult
from app.study.courses import matkul_of
from app.uploads.folder_ensurer import DriveFolderEnsurer, EnsureReport, safe_course_path
from app.uploads.legacy_folders import legacy_folders, legacy_report, semester_course_dirs
from app.uploads.recent import RecentAttachments
from tests.conftest import FakeClock
from tests.lms_helpers import FakeMoodle, make_config, no_sleep
from tests.test_lms_commands import FakeSync, call, seeded
from tests.upload_helpers import JPEG, NOW as UPLOAD_NOW, FakeDrive, arun, settings, tool_ctx

NOW = datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc)


class FakeMcp:
    """Records create_folder calls and keeps the folders it created, like the Drive server."""

    def __init__(self):
        self.calls: list[str] = []
        self.folders: set[str] = set()
        self.down = False
        self.write_disabled = False
        self.hang = False

    async def call_tool(self, name, arguments, *, retry_on_network):
        assert name == "create_folder" and retry_on_network is True
        if self.down:
            raise McpUnavailable("down")
        if self.hang:
            await asyncio.sleep(60)
        if self.write_disabled:
            return McpResult("write mode is disabled", True)
        path = arguments["path"]
        self.calls.append(path)
        parts = path.split("/")
        status = "exists" if path in self.folders else "created"
        for i in range(1, len(parts) + 1):
            self.folders.add("/".join(parts[:i]))
        return McpResult(json.dumps({"status": status, "path": path, "type": "directory"}), False)


def plans(*names, suffix=" PAGI1 (2026 Ganjil)"):
    return plan_courses([Course(i + 1, f"C{i}", n + suffix) for i, n in enumerate(names)], NOW)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


# ------------------------------------------------------------------ ensurer
@arun
async def test_ensure_creates_every_active_course_folder_under_the_semester():
    mcp = FakeMcp()
    report = await DriveFolderEnsurer(lambda: mcp).ensure(plans("Entrepreneur", "Big Data", "Data Mining"))
    assert report == EnsureReport(created=3, existed=0, failed=0)
    assert {"courses/2026-ganjil/entrepreneur", "courses/2026-ganjil/big-data",
            "courses/2026-ganjil/data-mining"} <= mcp.folders
    assert report.text == "Folder Drive: 3 dibuat, 0 sudah ada, 0 gagal"
    assert not [c for c in mcp.calls if "_" in c]  # no bot-managed folder is ever touched


@arun
async def test_second_run_creates_nothing_and_makes_no_calls():
    mcp = FakeMcp()
    ensurer = DriveFolderEnsurer(lambda: mcp)
    p = plans("Entrepreneur", "Big Data")
    await ensurer.ensure(p)
    calls = len(mcp.calls)
    report = await ensurer.ensure(p)
    assert (report.created, report.existed, report.failed) == (0, 2, 0)
    assert len(mcp.calls) == calls


@arun
async def test_a_new_process_counts_exists_responses_and_never_duplicates():
    mcp = FakeMcp()
    p = plans("Entrepreneur", "Big Data")
    await DriveFolderEnsurer(lambda: mcp).ensure(p)
    report = await DriveFolderEnsurer(lambda: mcp).ensure(p)  # fresh cache, like a restart
    assert (report.created, report.existed, report.failed) == (0, 2, 0)
    assert len([f for f in mcp.folders if f.endswith("/big-data")]) == 1


@arun
async def test_cache_expires_after_ttl_and_is_dropped_on_error():
    mcp, clock = FakeMcp(), Clock()
    ensurer = DriveFolderEnsurer(lambda: mcp, ttl=100, clock=clock)
    p = plans("Entrepreneur")
    await ensurer.ensure(p)
    n = len(mcp.calls)
    clock.t = 50
    await ensurer.ensure(p)
    assert len(mcp.calls) == n
    clock.t = 500
    report = await ensurer.ensure(p)
    assert len(mcp.calls) > n and report.existed == 1  # asked again, the folder was already there
    mcp.down = True
    clock.t = 1000
    assert (await ensurer.ensure(p)).failed == 1
    mcp.down = False
    assert (await ensurer.ensure(p)).existed == 1  # failure was not cached as success


@arun
@pytest.mark.parametrize("mode", ["down", "write_disabled", "hang", "no_client", "bad_json"])
async def test_failures_never_raise_and_are_counted(mode):
    mcp = FakeMcp()
    getter = lambda: mcp  # noqa: E731
    ensurer = DriveFolderEnsurer(getter, call_timeout=0.05, total_timeout=1)
    if mode == "no_client":
        ensurer = DriveFolderEnsurer(lambda: None)
    elif mode == "bad_json":
        async def bad(*a, **k):
            return McpResult("not json", False)
        mcp.call_tool = bad
    else:
        setattr(mcp, mode, True)
    report = await ensurer.ensure(plans("Entrepreneur", "Big Data"))
    if mode == "no_client":
        assert report.disabled
    else:
        assert report.failed >= 1 and report.created == 0


@arun
async def test_run_stops_after_repeated_failures_instead_of_hammering_a_dead_server():
    mcp = FakeMcp()
    mcp.write_disabled = True
    report = await DriveFolderEnsurer(lambda: mcp).ensure(plans(*[f"Matkul Nomor {c}" for c in "abcdefghij"]))
    assert report.failed == 10 and report.created == 0


@arun
async def test_disabled_ensurer_does_nothing():
    mcp = FakeMcp()
    report = await DriveFolderEnsurer(lambda: mcp, enabled=False).ensure(plans("Entrepreneur"))
    assert report.disabled and not mcp.calls


def test_only_plain_semester_course_paths_are_accepted():
    assert safe_course_path("courses/2026-ganjil/big-data")
    assert safe_course_path("courses/2026-ganjil")
    for bad in ["courses/_lms", "courses/_materi/x", "courses/../x", "courses/2026-ganjil/A b",
                "notes/2026-ganjil/x", "/courses/x", "courses/2026-ganjil/x/y", "courses", ""]:
        assert not safe_course_path(bad), bad


@arun
async def test_logs_contain_counts_only(caplog):
    mcp = FakeMcp()
    with caplog.at_level(logging.INFO, logger="app.uploads.folder_ensurer"):
        await DriveFolderEnsurer(lambda: mcp).ensure(plans("Entrepreneur Rahasia"))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "created=1" in text and "rahasia" not in text.lower() and "courses" not in text


# --------------------------------------------------------------- sync hook
COURSES_2026_GANJIL = [
    {"id": 21, "shortname": "CS23A0101", "fullname": "CS23A0101 - Entrepreneur PAGI1 (2026 Ganjil)",
     "enddate": 0, "hidden": False, "idnumber": "CS23A0101-20261", "startdate": 1785000000},
    {"id": 22, "shortname": "CS23A0300", "fullname": "Big Data Kelas SORE1 (2026 Ganjil)", "enddate": 0, "hidden": False},
    {"id": 23, "shortname": "CS23A0200", "fullname": "Data Mining MALAM1 (2026 Ganjil)", "enddate": 0, "hidden": False},
]
COURSES_NEXT = [
    {"id": 31, "shortname": "CS24A0101", "fullname": "Entrepreneur PAGI1 (2026 Genap)", "enddate": 0, "hidden": False},
    {"id": 32, "shortname": "CS24A0400", "fullname": "Pemrograman Mobile SORE2 (2026 Genap)", "enddate": 0, "hidden": False},
]


class Sink:
    async def __call__(self, text, markup=None):
        return None


def build_sync(payload, ensurer):
    moodle = FakeMoodle({"core_enrol_get_users_courses": payload})
    config = make_config()
    client = MoodleClient(config, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)
    sync = LmsSync(config, LmsStore(":memory:"), client, PayloadScheduleSource(), Sink(), FakeClock(NOW))
    sync.folder_ensurer = ensurer
    return sync, moodle


def test_sync_creates_folders_for_all_active_courses_and_is_idempotent():
    mcp = FakeMcp()
    sync, _ = build_sync(COURSES_2026_GANJIL, DriveFolderEnsurer(lambda: mcp))
    first = asyncio.run(sync.run_once())
    assert first.status == STATUS_OK and first.folders == "Folder Drive: 3 dibuat, 0 sudah ada, 0 gagal"
    assert {f for f in mcp.folders if f.count("/") == 2} == {
        "courses/2026-ganjil/entrepreneur", "courses/2026-ganjil/big-data",
        "courses/2026-ganjil/data-mining",
    }
    calls = len(mcp.calls)
    second = asyncio.run(sync.run_once())
    assert second.folders == "Folder Drive: 0 dibuat, 3 sudah ada, 0 gagal" and len(mcp.calls) == calls


def test_semester_hints_survive_the_lms_database_roundtrip():
    sync, _ = build_sync(COURSES_2026_GANJIL, None)
    asyncio.run(sync.run_once())
    stored = {c.id: c for c in sync.store.list_courses()}
    assert stored[21].idnumber == "CS23A0101-20261" and stored[21].startdate == 1785000000


@pytest.mark.parametrize("mode", ["down", "write_disabled"])
def test_sync_succeeds_when_drive_is_unreachable_or_write_is_off(mode):
    mcp = FakeMcp()
    setattr(mcp, mode, True)
    sync, _ = build_sync(COURSES_2026_GANJIL, DriveFolderEnsurer(lambda: mcp))
    result = asyncio.run(sync.run_once())
    assert result.status == STATUS_OK and result.courses == 3
    assert "3 gagal" in result.folders and sync.store.get_state("last_status") == STATUS_OK


def test_sync_succeeds_when_the_ensurer_itself_blows_up():
    class Boom:
        async def ensure(self, plans):
            raise RuntimeError("boom")

    sync, _ = build_sync(COURSES_2026_GANJIL, Boom())
    result = asyncio.run(sync.run_once())
    assert result.status == STATUS_OK and result.folders == ""


def test_sync_without_ensurer_or_with_no_mcp_client_has_no_folder_line():
    sync, _ = build_sync(COURSES_2026_GANJIL, None)
    assert asyncio.run(sync.run_once()).folders == ""
    sync, _ = build_sync(COURSES_2026_GANJIL, DriveFolderEnsurer(lambda: None))
    assert asyncio.run(sync.run_once()).folders == ""


def test_semester_rollover_creates_new_semester_and_leaves_the_old_one_alone():
    mcp = FakeMcp()
    sync, moodle = build_sync(COURSES_2026_GANJIL, DriveFolderEnsurer(lambda: mcp))
    asyncio.run(sync.run_once())
    old = set(mcp.folders)
    moodle.responses["core_enrol_get_users_courses"] = COURSES_NEXT
    result = asyncio.run(sync.run_once())
    assert result.folders == "Folder Drive: 2 dibuat, 0 sudah ada, 0 gagal"
    assert {"courses/2026-genap/entrepreneur", "courses/2026-genap/pemrograman-mobile"} <= mcp.folders
    assert old <= mcp.folders  # the archive is still there, nothing was removed or renamed
    assert all(c.startswith("courses/2026-") for c in mcp.calls)  # only create_folder ever called


def test_uploads_follow_the_new_semester_after_rollover():
    sync, moodle = build_sync(COURSES_2026_GANJIL, None)
    asyncio.run(sync.run_once())
    first = asyncio.run(upload_to(sync.store, "Entrepreneur"))
    moodle.responses["core_enrol_get_users_courses"] = COURSES_NEXT
    asyncio.run(sync.run_once())
    second = asyncio.run(upload_to(sync.store, "Entrepreneur"))
    assert first.startswith("courses/2026-ganjil/entrepreneur/")
    assert second.startswith("courses/2026-genap/entrepreneur/")


async def upload_to(store, cover):
    d = FakeDrive()
    d.files["/file/bot/fid"] = JPEG
    tool = build_upload_tools(d.uploader(), settings(), None)[0]
    rec = RecentAttachments(600)
    item = rec.put(1, file_id="fid", kind="document", mime="image/jpeg", name="laporan.pdf",
                   size=len(JPEG), caption="", snippet=f"Mata kuliah {cover}")
    ctx = tool_ctx(d.bot(), {"recent_attachments": rec, "lms_sync": NS(store=store)}, recent=item)
    await tool.handler(ctx, {"title": "Laporan akhir", "folder": ""})
    return d.uploads[0]["params"]["path"]


@arun
async def test_lazy_creation_path_goes_through_the_upload_endpoint_when_ensure_never_ran():
    store = LmsStore(":memory:")
    store.replace_courses([Course(1, "X", "Big Data SORE1 (2026 Ganjil)")])
    path = await upload_to(store, "Big Data")
    assert path.startswith("courses/2026-ganjil/big-data/")  # the server creates the parents


# --------------------------------------------------------- upload + legacy
@arun
async def test_legacy_folders_are_never_chosen_but_an_explicit_request_for_them_is_honoured(tmp_path):
    root = tmp_path / "drive"
    for name in ("datamining", "entrepreneur-pagi1", "_materi"):
        (root / "courses" / name).mkdir(parents=True)
    (root / "courses" / "datamining" / "lama.pdf").write_bytes(b"x")
    reader = DriveReader(str(root), send_max_bytes=1000)
    store = LmsStore(":memory:")
    store.replace_courses([Course(1, "A", "Data Mining PAGI1 (2026 Ganjil)")])

    async def run(folder, user_text=""):
        d = FakeDrive(); d.files["/file/bot/fid"] = JPEG
        tool = build_upload_tools(d.uploader(), settings(), reader)[0]
        rec = RecentAttachments(600)
        item = rec.put(1, file_id="fid", kind="document", mime="image/jpeg", name="scan.pdf", size=len(JPEG))
        ctx = tool_ctx(d.bot(), {"recent_attachments": rec, "lms_sync": NS(store=store)}, recent=item)
        ctx.user_text = user_text
        await tool.handler(ctx, {"title": "Hasil scan", "folder": folder})
        return d.uploads[0]["params"]["path"]

    assert (await run("courses/datamining")).startswith("courses/2026-ganjil/data-mining/")
    assert (await run("courses/datamining", "simpan ke courses/datamining")).startswith("courses/datamining/")
    assert (await run("courses/2026-ganjil/data-mining")).startswith("courses/2026-ganjil/data-mining/")
    assert (await run("dokumen/arsip")).startswith("dokumen/arsip/")
    assert sorted(p.name for p in (root / "courses").iterdir()) == ["_materi", "datamining", "entrepreneur-pagi1"]
    assert (root / "courses" / "datamining" / "lama.pdf").read_bytes() == b"x"


def test_legacy_report_is_read_only_and_lists_suggestions(tmp_path):
    root = tmp_path / "drive"
    for name in ("datamining", "entrepreneur-pagi1", "random-lama", "_lms", "_materi", "2026-ganjil"):
        (root / "courses" / name).mkdir(parents=True)
    (root / "courses" / "2026-ganjil" / "big-data").mkdir()
    reader = DriveReader(str(root), send_max_bytes=1000)
    refs = __import__("app.uploads.folder_choice", fromlist=["x"]).refs_for_courses(
        [Course(1, "A", "Data Mining (2026 Ganjil)"), Course(2, "B", "Entrepreneur (2026 Ganjil)")]
    )
    assert legacy_folders(reader) == ["datamining", "entrepreneur-pagi1", "random-lama"]
    assert semester_course_dirs(reader) == ["courses/2026-ganjil/big-data"]
    assert dict(legacy_report(reader, refs)) == {
        "courses/datamining": "courses/2026-ganjil/data-mining",
        "courses/random-lama": "",
        "courses/entrepreneur-pagi1": "courses/2026-ganjil/entrepreneur",
    }
    assert legacy_folders(None) == [] and legacy_folders(DriveReader("", send_max_bytes=1)) == []


def test_lms_folder_command_lists_legacy_folders_without_touching_them(tmp_path):
    root = tmp_path / "drive"
    (root / "courses" / "datamining").mkdir(parents=True)
    s = LmsStore(":memory:")
    s.replace_courses([Course(1, "A", "Data Mining (2026 Ganjil)")])
    sync = FakeSync(s)
    msg = _run_cmd("/lms folder", sync, NS(drive_root_dir=str(root)))
    assert "courses/datamining" in msg[0] and "courses/2026-ganjil/data-mining" in msg[0]
    assert (root / "courses" / "datamining").is_dir()
    assert _run_cmd("/lms folder", sync, NS(drive_root_dir=""))[0].startswith("Drive belum terpasang")


def _run_cmd(text, sync, settings_obj):
    from tests.test_lms_commands import Msg, NOW as CMD_NOW, run

    msg = Msg(text)
    data = {"clock": FakeClock(CMD_NOW.astimezone(timezone.utc)), "lms_sync": sync, "settings": settings_obj}
    run(commands.lms_command(NS(effective_message=msg), NS(application=NS(bot_data=data))))
    return msg.sent


def test_lms_sync_command_shows_the_folder_line():
    ok = FakeSync(seeded(), SyncResult(STATUS_OK, 2, 3, 4, folders="Folder Drive: 2 dibuat, 1 sudah ada, 0 gagal"))
    out = call(commands.lms_command, "/lms sync", ok)
    assert "2 matkul, 3 tugas, 4 jadwal" in out[1] and "Folder Drive: 2 dibuat, 1 sudah ada, 0 gagal" in out[1]
    plain = call(commands.lms_command, "/lms sync", FakeSync(seeded(), SyncResult(STATUS_OK, 2, 3, 4)))
    assert "Folder Drive" not in plain[1]


# ------------------------------------------- _lms and _materi stay separate
def test_lms_folder_stays_protected_and_materi_uses_the_clean_slug():
    assert clean_folder("courses/_lms/x") is None
    assert clean_folder("courses/2026-ganjil/big-data") == "courses/2026-ganjil/big-data"
    assert course_dir("Entrepreneur PAGI1 (2026 Ganjil)") == "entrepreneur"
    assert course_dir("Kelas PAGI1") == "kelas-pagi1"  # nothing usable is left, keep the old slug
    assert target_folder("CS23A0101 - Entrepreneur Kelas SORE1") == "courses/_materi/entrepreneur/soal"
    assert target_rel_path("Big Data MALAM1", "Modul 1.pdf", "55") == "big-data/modul-1-55.pdf"


def test_ensure_plan_never_targets_lms_or_materi():
    p = plan_courses([Course(1, "A", "_lms (2026 Ganjil)"), Course(2, "B", "Big Data (2026 Ganjil)")], NOW)
    assert all(safe_course_path(x.path) for x in p)
    assert all(not seg.startswith("_") for x in p for seg in x.path.split("/"))


def test_study_course_name_skips_the_semester_folder():
    assert matkul_of("courses/2026-ganjil/big-data/modul.pdf") == "big-data"
    assert matkul_of("courses/datamining/modul.pdf") == "datamining"
    assert matkul_of("courses/2026-ganjil/modul.pdf") == "2026-ganjil"
