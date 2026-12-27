"""Phase 6: schedule auto-sync, safe assignment submission, academic read tools."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agent.tools import Risk, ToolContext, ToolRegistry
from app.agent.tools_lms_academic import build_lms_academic_tools
from app.agent.tools_lms_submit import build_submit_tools
from app.lms import submit as sub
from app.lms.client import LmsApiError, LmsFunctionNotAllowed, MoodleClient
from app.lms.config import LmsConfig
from app.lms.models import Assignment, Course
from app.lms.parse import enrich_courses, parse_course_details
from app.lms.schedule_source import (
    FileScheduleSource,
    MergeScheduleSource,
    PayloadScheduleSource,
    parse_jadwal_json,
)
from app.lms.store import LmsStore
from app.routing import MessageFacts, MessageKind, ReplyTarget, Route, decide_route

NOW = datetime(2026, 3, 4, 9, 0, tzinfo=timezone.utc)
NOW_TS = int(NOW.timestamp())


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------- schedule

COURSE = Course(1, "PWL", "Pemrograman Web Lanjutan", teachers=("Dr. Budi", "Ani"))
JADWAL = '[{"nama_hari":"Senin","jam_mulai":"08.00","jam_selesai":"10.25","ruang_kuliah":"Ruang 302"},{"nama_hari":"Rabu","jam_mulai":"13.00","jam_selesai":"15.30","ruang_kuliah":"Lab 1"}]'


def test_parse_jadwal_json_multiple_sessions_and_teacher():
    entries = parse_jadwal_json(JADWAL, COURSE)
    assert [(e.day, e.start, e.end, e.room) for e in entries] == [
        (0, "08:00", "10:25", "Ruang 302"),
        (2, "13:00", "15:30", "Lab 1"),
    ]
    assert entries[0].teacher == "Dr. Budi, Ani"


@pytest.mark.parametrize("value", ["", "   ", "not json", "{}", "[1, 2]", '[{"nama_hari":"Hari X"}]', "null", '"x"'])
def test_parse_jadwal_json_is_tolerant(value):
    assert parse_jadwal_json(value, COURSE) == []


def test_payload_source_uses_json_field_then_falls_back_to_text():
    with_json = Course(1, "A", "A", customfields=(("jadwal_kelas", JADWAL),))
    text_only = Course(2, "B", "B", summary="Selasa 09.00-10.40 Ruang 12")
    empty = Course(3, "C", "C", customfields=(("jadwal_kelas", ""),))
    out = PayloadScheduleSource().entries([with_json, text_only, empty])
    assert {e.course_id for e in out} == {1, 2}
    assert len([e for e in out if e.course_id == 1]) == 2


def test_enrich_courses_adds_fields_and_teachers():
    payload = [
        {
            "id": 1,
            "customfields": [{"shortname": "jadwal_kelas", "name": "Jadwal", "value": JADWAL}],
            "contacts": [{"id": 5, "fullname": "Dr. Budi"}, {"fullname": "Dr. Budi"}, {"fullname": "Ani"}],
        },
        {"id": 2, "customfields": None, "contacts": None},
    ]
    base = [Course(1, "A", "A"), Course(2, "B", "B"), Course(3, "C", "C")]
    out = enrich_courses(base, parse_course_details(payload))
    assert out[0].teachers == ("Dr. Budi", "Ani") and out[0].customfields[0][0] == "jadwal_kelas"
    assert out[1].teachers == () and out[2] == base[2]


def test_merge_source_manual_file_overrides_same_slot(tmp_path):
    f = tmp_path / "jadwal.json"
    f.write_text(json.dumps([{"matkul": "pemrograman web", "hari": "senin", "mulai": "08.00", "ruang": "Ruang 999"}]))
    course = Course(1, "PWL", "Pemrograman Web Lanjutan", customfields=(("jadwal_kelas", JADWAL),), teachers=("X",))
    out = MergeScheduleSource(PayloadScheduleSource(), FileScheduleSource(str(f))).entries([course])
    assert len(out) == 2
    assert next(e for e in out if e.day == 0).room == "Ruang 999"


def test_store_keeps_teacher_and_migrates():
    store = LmsStore(":memory:")
    assert store.schema_version >= 3
    store.replace_schedule(parse_jadwal_json(JADWAL, COURSE))
    assert store.list_schedule(0)[0].teacher == "Dr. Budi, Ani"


def test_views_show_teacher():
    from app.lms import views

    store = LmsStore(":memory:")
    store.replace_schedule(parse_jadwal_json(JADWAL, COURSE))
    text = views.format_week_schedule(store.list_schedule())
    assert "Dr. Budi" in text and "Ruang 302" in text


# ------------------------------------------------------ client guardrails

def test_client_write_allowlist_is_enforced():
    cfg = LmsConfig(token="t")
    c = MoodleClient(cfg)
    with pytest.raises(LmsFunctionNotAllowed):
        run(c.call("mod_assign_save_submission", {}))
    with pytest.raises(LmsFunctionNotAllowed):
        run(c.call_write("core_course_get_contents", {}))
    with pytest.raises(LmsFunctionNotAllowed):
        run(c.call_write("core_user_update_users", {}))


# -------------------------------------------------------------- submit rules

def _item(**over):
    base = {
        "id": 12, "course": 1, "name": "UAS", "duedate": NOW_TS + 86400, "cutoffdate": 0,
        "allowsubmissionsfromdate": 0, "submissiondrafts": 0, "nosubmissions": 0,
        "configs": [
            {"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "1"},
            {"subtype": "assignsubmission", "plugin": "file", "name": "maxsubmissionsizebytes", "value": "1048576"},
            {"subtype": "assignsubmission", "plugin": "file", "name": "filetypeslist", "value": ".pdf,.zip"},
            {"subtype": "assignsubmission", "plugin": "onlinetext", "name": "enabled", "value": "0"},
        ],
    }
    base.update(over)
    return base


def test_parse_filetypes_groups_and_unknown():
    assert sub.parse_filetypes("") == ((), False)
    assert sub.parse_filetypes("*") == ((), False)
    exts, unknown = sub.parse_filetypes("document,.zip")
    assert ".pdf" in exts and ".zip" in exts and not unknown
    assert sub.parse_filetypes("application/x-foo") == ((), True)


@pytest.mark.parametrize(
    "rule_over,state,source,needle",
    [
        ({}, sub.SubmissionState(locked=True), sub.SubmitSource("file", "a.pdf", 10), "terkunci"),
        ({}, sub.SubmissionState(can_edit=False), sub.SubmitSource("file", "a.pdf", 10), "tidak bisa diedit"),
        ({"cutoffdate": NOW_TS - 5}, sub.SubmissionState(), sub.SubmitSource("file", "a.pdf", 10), "cutoff"),
        ({"allowsubmissionsfromdate": NOW_TS + 99}, sub.SubmissionState(), sub.SubmitSource("file", "a.pdf", 10), "belum dibuka"),
        ({}, sub.SubmissionState(), sub.SubmitSource("file", "a.exe", 10), "tidak diizinkan"),
        ({}, sub.SubmissionState(), sub.SubmitSource("file", "a.pdf", 5 * 1024 * 1024), "melebihi batas"),
        ({}, sub.SubmissionState(), sub.SubmitSource("text", text="halo"), "tidak menerima teks"),
        ({"nosubmissions": 1}, sub.SubmissionState(), sub.SubmitSource("file", "a.pdf", 10), "tidak menerima pengumpulan"),
    ],
)
def test_check_submission_blocks(rule_over, state, source, needle):
    rules = sub.parse_rules(_item(**rule_over))
    reasons = sub.check_submission(rules, state, source, NOW_TS)
    assert any(needle in r for r in reasons), reasons


def test_check_submission_allows_valid_file_and_marks_late():
    rules = sub.parse_rules(_item(duedate=NOW_TS - 10))
    assert sub.check_submission(rules, sub.SubmissionState(), sub.SubmitSource("file", "a.PDF", 100), NOW_TS) == []
    assert "terlambat" in sub.late_note(rules, NOW_TS)


def test_parse_state_files_and_status():
    payload = {
        "lastattempt": {
            "locked": False, "canedit": True,
            "submission": {
                "status": "submitted", "timemodified": NOW_TS,
                "plugins": [{"type": "file", "fileareas": [{"files": [{"filename": "a.pdf", "filesize": 7}]}]}],
            },
        }
    }
    st = sub.parse_state(payload)
    assert st.status == "submitted" and st.files == (("a.pdf", 7),)
    assert sub.parse_state({}).status == "new"


# ------------------------------------------------------------- submit tools

class FakeClient:
    def __init__(self, item=None, status="new", fail_save=None, record=True, final=False):
        self.item = item or _item(submissiondrafts=1 if final else 0)
        self.status_value = status
        self.fail_save = fail_save
        self.record = record
        self.uploaded: list[tuple[str, int]] = []
        self.calls: list[str] = []
        self.files: list = []

    async def assignments(self, ids):
        return [self.item]

    async def submission_status(self, assign_id):
        files = [{"filename": n, "filesize": s} for n, s in self.files]
        return {
            "lastattempt": {
                "locked": False, "canedit": True,
                "submission": {
                    "status": self.status_value, "timemodified": NOW_TS,
                    "plugins": [{"type": "file", "fileareas": [{"files": files}]}],
                },
            }
        }

    async def upload_draft(self, fh, filename, itemid=0):
        data = fh.read()
        self.uploaded.append((filename, len(data)))
        self.calls.append("upload")
        self._pending = (filename, len(data))
        return 555

    async def call_write(self, function, params=None):
        self.calls.append(function)
        if function == "mod_assign_save_submission":
            if self.fail_save:
                raise self.fail_save
            if self.record and hasattr(self, "_pending"):
                self.files = [self._pending]
                self.status_value = "draft"
            return []
        if function == "mod_assign_submit_for_grading":
            self.status_value = "submitted"
            return []
        if function == "core_files_get_unused_draft_itemid":
            return {"itemid": 77}
        raise AssertionError(function)


class FakeTgFile:
    def __init__(self, data):
        self.data = data

    async def download_to_memory(self, buf):
        buf.write(self.data)


class FakeBot:
    def __init__(self, data=b"%PDF" + b"x" * 100):
        self.data = data

    async def get_file(self, file_id):
        return FakeTgFile(self.data)


def _ctx(client, attachment=None, mode="chat", bot=None):
    store = LmsStore(":memory:")
    store.replace_assignments([Assignment("assign:12", 1, "Pemrograman Web Lanjutan", "UAS Pemrograman Web", NOW_TS + 86400)])
    store.replace_courses([COURSE])
    sync = SimpleNamespace(store=store, client=client, config=SimpleNamespace())
    ctx = ToolContext({"lms_sync": sync}, bot or FakeBot(), 7, NOW, mode)
    ctx.attachment = attachment
    return ctx


ATT = {"file_id": "F1", "name": "uas-web.pdf", "size": 104}


def _tools(reader=None):
    return {t.name: t for t in build_submit_tools(reader)}


def _plan_id(text: str) -> str:
    return text.split("plan_id=")[1].split(";")[0]


def test_cek_then_kumpul_uploads_and_verifies():
    client = FakeClient()
    ctx = _ctx(client, ATT)
    t = _tools()
    out = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas web", "source": "telegram"}))
    assert "Belum ada yang dikirim" in out and not client.calls
    pid = _plan_id(out)
    card = t["lms_tugas_kumpul"].confirm_summary(ctx, {"plan_id": pid})
    assert "UAS Pemrograman Web" in card and "uas-web.pdf" in card and "Telegram" in card
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert res.startswith("Berhasil") and "uas-web.pdf" in res
    assert client.uploaded == [("uas-web.pdf", 104)]
    # single use: a second run is refused and nothing is uploaded again
    again = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert "kedaluwarsa" in again and len(client.uploaded) == 1


def test_cek_matches_task_cmid_and_uses_instance_id():
    client = FakeClient(item=_item(id=412, cmid=12))
    seen: list[int] = []
    orig = client.submission_status

    async def spy(assign_id):
        seen.append(assign_id)
        return await orig(assign_id)

    client.submission_status = spy
    ctx = _ctx(client, ATT)  # task id is assign:12 (the cmid)
    t = _tools()
    out = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas web", "source": "telegram"}))
    assert "Siap dikumpulkan" in out and seen == [412]
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": _plan_id(out)}))
    assert res.startswith("Berhasil") and set(seen) == {412}


def test_kumpul_does_final_submit_when_required():
    client = FakeClient(final=True)
    ctx = _ctx(client, ATT)
    t = _tools()
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "telegram"})))
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert res.startswith("Berhasil") and "mod_assign_submit_for_grading" in client.calls


def test_kumpul_does_not_claim_success_when_lms_has_no_record():
    client = FakeClient(record=False)
    ctx = _ctx(client, ATT)
    t = _tools()
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "telegram"})))
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert res.startswith("Belum berhasil")


def test_kumpul_reports_lms_rejection_reason():
    client = FakeClient(fail_save=LmsApiError("submissionlocked", "Pengumpulan ditutup dosen"))
    ctx = _ctx(client, ATT)
    t = _tools()
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "telegram"})))
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert "Pengumpulan ditutup dosen" in res and "Berhasil" not in res


def test_cek_refuses_locked_and_wrong_type_before_any_upload():
    client = FakeClient(item=_item(cutoffdate=NOW_TS - 1))
    ctx = _ctx(client, ATT)
    out = run(_tools()["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "telegram"}))
    assert out.startswith("Tidak bisa dikumpulkan") and "cutoff" in out and not client.calls
    client = FakeClient()
    ctx = _ctx(client, {"file_id": "F", "name": "a.exe", "size": 10})
    out = run(_tools()["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "telegram"}))
    assert "tidak diizinkan" in out and not client.calls


def test_cek_needs_attachment_and_unique_task():
    ctx = _ctx(FakeClient(), None)
    assert "Tidak ada file terlampir" in run(_tools()["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "telegram"}))
    assert "Tidak ada tugas aktif" in run(_tools()["lms_tugas_cek"].handler(ctx, {"task": "kimia", "source": "telegram"}))


def test_drive_source_streams_from_reader(tmp_path):
    from app.drive.reader import DriveReader

    root = tmp_path / "drive"
    (root / "courses").mkdir(parents=True)
    (root / "courses" / "uas-web.pdf").write_bytes(b"%PDF" + b"y" * 50)
    reader = DriveReader(str(root), send_max_bytes=10 * 1024 * 1024)
    client = FakeClient()
    ctx = _ctx(client, None)
    t = _tools(reader)
    out = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "drive", "drive_path": "courses/uas-web.pdf"}))
    pid = _plan_id(out)
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert res.startswith("Berhasil") and client.uploaded == [("uas-web.pdf", 54)]
    bad = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "drive", "drive_path": "../etc/passwd"}))
    assert "tidak valid" in bad.lower()


def test_online_text_submission():
    item = _item(configs=[
        {"subtype": "assignsubmission", "plugin": "onlinetext", "name": "enabled", "value": "1"},
        {"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "0"},
    ])
    client = FakeClient(item=item)

    async def status(assign_id):
        return {"lastattempt": {"submission": {"status": "draft", "timemodified": NOW_TS, "plugins": [
            {"type": "onlinetext", "editorfields": [{"text": "jawaban saya"}]}]}}}

    client.submission_status = status
    ctx = _ctx(client, None)
    t = _tools()
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas", "source": "text", "text": "jawaban saya"})))
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert res.startswith("Berhasil")


def test_registry_demands_confirmation_and_refuses_routine():
    client = FakeClient()
    ctx = _ctx(client, ATT)
    reg = ToolRegistry()
    for tool in build_submit_tools(None):
        reg.register(tool)
    pid = _plan_id(run(reg.get("lms_tugas_cek").handler(ctx, {"task": "uas", "source": "telegram"})))
    deadline = time.monotonic() + 30
    out = run(reg.execute(ctx, "lms_tugas_kumpul", json.dumps({"plan_id": pid}), deadline=deadline, tool_timeout=5, output_chars=500))
    assert out.kind == "confirm" and "UAS Pemrograman Web" in out.pending.summary
    assert not client.calls
    names = [t["function"]["name"] for t in reg.openai_tools(allow_destructive=False)]
    assert "lms_tugas_kumpul" not in names and "lms_tugas_cek" in names
    # unknown plan: no confirmation card is offered at all
    out = run(reg.execute(ctx, "lms_tugas_kumpul", json.dumps({"plan_id": "nonexistent1"}), deadline=deadline, tool_timeout=5, output_chars=500))
    assert out.kind == "error"
    assert reg.get("lms_tugas_kumpul").risk is Risk.DESTRUCTIVE


# --------------------------------------------------------- academic tools

class AcademicClient:
    async def forums(self, ids):
        return [{"id": 9, "course": 1, "type": "news", "name": "Pengumuman"}]

    async def forum_discussions(self, forum_id, perpage=5):
        return [{"subject": "UTS dimajukan", "message": "<p>UTS hari <b>Rabu</b></p>", "timemodified": NOW_TS, "userfullname": "Dr. Budi"}]

    async def quizzes(self, ids):
        return [
            {"name": "Quiz 1", "course": 1, "timeopen": NOW_TS - 100, "timeclose": NOW_TS + 3600, "timelimit": 1800},
            {"name": "Quiz lama", "course": 1, "timeopen": NOW_TS - 9000, "timeclose": NOW_TS - 100},
        ]

    async def grade_items(self, course_id, user_id):
        return [
            {"itemname": "Tugas 1", "gradeformatted": "85,00", "percentageformatted": "85 %"},
            {"itemname": "UTS", "gradeformatted": "-"},
        ]

    async def site_info(self):
        return {"userid": 42, "fullname": "A"}


def _acad_ctx():
    store = LmsStore(":memory:")
    store.replace_courses([COURSE])
    sync = SimpleNamespace(store=store, client=AcademicClient())
    return ToolContext({"lms_sync": sync}, None, 7, NOW)


def test_academic_tools():
    tools = {t.name: t for t in build_lms_academic_tools(grades=True)}
    ctx = _acad_ctx()
    ann = run(tools["lms_pengumuman"].handler(ctx, {}))
    assert "UTS dimajukan" in ann and "Rabu" in ann and "<b>" not in ann
    quiz = run(tools["lms_quiz"].handler(ctx, {}))
    assert "Quiz 1" in quiz and "Quiz lama" not in quiz and "sedang dibuka" in quiz
    grades = run(tools["lms_nilai"].handler(ctx, {"course": "pemrograman"}))
    assert "Tugas 1: 85,00" in grades and "UTS" not in grades
    assert "tidak ditemukan" in run(tools["lms_nilai"].handler(ctx, {"course": "kimia"}))
    assert all(t.risk is Risk.READ for t in tools.values())


# ------------------------------------------------------------------ routing

def _facts(kind, agent=True, reply=ReplyTarget.NONE, forward=False):
    return MessageFacts(kind, False, forward, False, reply, False, agent)


def test_document_with_submit_caption_routes_to_agent():
    assert decide_route(_facts(MessageKind.DOCUMENT_SUBMIT)) is Route.AGENT
    assert decide_route(_facts(MessageKind.DOCUMENT_SUBMIT, agent=False)) is Route.CAPTURE
    assert decide_route(_facts(MessageKind.DOCUMENT_SUBMIT, forward=True)) is Route.CAPTURE


def test_dispatch_kind_detection():
    from app.dispatch import _kind

    doc = SimpleNamespace(mime_type="application/pdf", file_name="a.pdf")
    msg = lambda **kw: SimpleNamespace(text=None, voice=None, audio=None, photo=None, **kw)  # noqa: E731
    assert _kind(msg(document=doc, caption="Kumpulin file ini ke tugas UAS")) is MessageKind.DOCUMENT_SUBMIT
    assert _kind(msg(document=doc, caption="catatan rapat")) is MessageKind.DOCUMENT_SUBMIT
    img = SimpleNamespace(mime_type="image/png", file_name="a.png")
    assert _kind(msg(document=img, caption="submit ini")) is MessageKind.DOCUMENT_SUBMIT
    assert _kind(msg(document=img, caption=None)) is MessageKind.IMAGE_DOCUMENT
