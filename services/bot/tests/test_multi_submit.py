"""LMS submit: fuzzy task matching, several files in one plan, discovery and limits."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from app.agent.tools import ToolContext, ToolRegistry
from app.agent.tools_lms_submit import build_submit_tools
from app.drive.reader import DriveReader
from app.lms import submit as sub
from app.lms.models import Assignment, Course
from app.lms.store import LmsStore
from app.lms.task_match import match_assignments
from app.uploads.recent import RECENT_KEY, RecentAttachments
from tests.test_phase6_lms import NOW, NOW_TS, FakeBot, FakeClient, _item, _plan_id, run

TECHNO = Assignment("assign:21", 2, "Entrepreneur", "UAS Entrepreneur", NOW_TS + 86400)
WEB = Assignment("assign:12", 1, "Pemrograman Web Lanjutan", "UAS Pemrograman Web", NOW_TS + 86400)
MINING = Assignment("assign:30", 3, "Data Mining", "UAS Data Mining", NOW_TS + 86400)
ALL = [TECHNO, WEB, MINING]


def names(found):
    return [a.name for a in found]


@pytest.mark.parametrize("q", ["uas entre", "uas entrepr", "uas entreprenour", "UAS Entrepreneur", "entre"])
def test_matcher_resolves_abbreviations_and_typos(q):
    assert names(match_assignments(q, ALL)) == ["UAS Entrepreneur"]


def test_matcher_asks_only_when_candidates_tie():
    assert sorted(names(match_assignments("uas", ALL))) == sorted(a.name for a in ALL)
    assert match_assignments("kimia dasar", ALL) == []
    assert names(match_assignments("uas web", ALL)) == ["UAS Pemrograman Web"]
    assert len(match_assignments("", ALL)) == 3


def test_matcher_does_not_cross_courses():
    assert match_assignments("uas entre", [WEB, MINING]) == []


# ------------------------------------------------------------------ tool helpers
def _rules_item(max_files=3, **over):
    item = _item(**over)
    item["configs"] = [c for c in item["configs"] if c["name"] != "filetypeslist"]
    item["configs"].append(
        {"subtype": "assignsubmission", "plugin": "file", "name": "maxfilesubmissions", "value": str(max_files)}
    )
    item["configs"].append(
        {"subtype": "assignsubmission", "plugin": "file", "name": "filetypeslist", "value": ".pdf,.pptx"}
    )
    return item


class MultiClient(FakeClient):
    def __init__(self, item):
        super().__init__(item=item)
        self.itemids: list[int] = []
        self.save_params: list = []
        self.pending: list[tuple[str, int]] = []

    async def upload_draft(self, fh, filename, itemid=0):
        data = fh.read()
        self.uploaded.append((filename, len(data)))
        self.itemids.append(itemid)
        self.pending.append((filename, len(data)))
        return 555

    async def call_write(self, function, params=None):
        if function == "mod_assign_save_submission":
            self.save_params.append(params)
            self.calls.append(function)
            self.files = list(self.pending)
            self.status_value = "draft"
            return []
        return await super().call_write(function, params)


def _setup(tmp_path, client, assignments=ALL, recent=True, drive_files=None, tg=()):
    root = tmp_path / "drive"
    (root / "courses" / "entrepreneur").mkdir(parents=True)
    for rel, data in (drive_files or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    reader = DriveReader(str(root), send_max_bytes=10 * 1024 * 1024)
    store = LmsStore(":memory:")
    store.replace_assignments(list(assignments))
    store.replace_courses([Course(1, "WEB", "Pemrograman Web Lanjutan"), Course(2, "TECHNO", "Entrepreneur")])
    sync = SimpleNamespace(store=store, client=client, config=SimpleNamespace())
    rec = RecentAttachments(3600)
    bot_data = {"lms_sync": sync, RECENT_KEY: rec}
    ctx = ToolContext(bot_data, FakeBot(b"%PDF" + b"z" * 60), 7, NOW, "chat")
    return ctx, reader, rec


def _tools(reader):
    return {t.name: t for t in build_submit_tools(reader)}


def _saved(rec, name, path, size=64, fid=None):
    item = rec.put(7, file_id=fid or "id-" + name, kind="document", name=name, size=size)
    item.uploads["courses/entrepreneur"] = path
    return item


FILES = {
    "courses/entrepreneur/laporan.pdf": b"%PDF" + b"a" * 40,
    "courses/entrepreneur/slide.pptx": b"PK" + b"b" * 70,
}


def _two_saved(tmp_path, max_files=3):
    client = MultiClient(_rules_item(max_files=max_files, id=21))
    ctx, reader, rec = _setup(tmp_path, client, drive_files=FILES)
    _saved(rec, "laporan.pdf", "courses/entrepreneur/laporan.pdf", 44)
    _saved(rec, "slide.pptx", "courses/entrepreneur/slide.pptx", 72)
    return client, ctx, reader, rec


def test_two_saved_files_build_one_plan_without_questions(tmp_path):
    client, ctx, reader, _ = _two_saved(tmp_path)
    t = _tools(reader)
    out = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entre"}))
    assert "Siap dikumpulkan" in out and "UAS Entrepreneur" in out
    assert "laporan.pdf" in out and "slide.pptx" in out
    assert not client.calls and not client.uploaded  # nothing sent before confirmation
    card = t["lms_tugas_kumpul"].confirm_summary(ctx, {"plan_id": _plan_id(out)})
    assert "UAS Entrepreneur" in card and "File (2)" in card
    assert "laporan.pdf" in card and "slide.pptx" in card and "Entrepreneur" in card
    plan = json.loads(ctx.bot_data["lms_sync"].store.get_state("submit_plan"))
    assert [f["name"] for f in plan["files"]] == ["laporan.pdf", "slide.pptx"]


def test_kumpul_uploads_all_files_to_the_same_itemid_and_saves_once(tmp_path):
    client, ctx, reader, _ = _two_saved(tmp_path)
    t = _tools(reader)
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entrepr"})))
    res = run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))
    assert res.startswith("Berhasil"), res
    assert [n for n, _ in client.uploaded] == ["laporan.pdf", "slide.pptx"]
    assert client.itemids == [0, 555]  # second file joins the draft of the first
    assert len(client.save_params) == 1
    assert client.save_params[0]["plugindata"] == {"files_filemanager": 555}
    assert "laporan.pdf" in res and "slide.pptx" in res
    assert "kedaluwarsa" in run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid}))


def test_success_needs_every_file_recorded(tmp_path):
    client, ctx, reader, _ = _two_saved(tmp_path)

    async def one_only(function, params=None):
        if function == "mod_assign_save_submission":
            client.files = client.pending[:1]
            client.status_value = "draft"
            return []
        raise AssertionError(function)

    client.call_write = one_only
    t = _tools(reader)
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entrepr"})))
    assert run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid})).startswith("Belum berhasil")


def test_single_file_assignment_explains_limit_and_makes_no_plan(tmp_path):
    client, ctx, reader, _ = _two_saved(tmp_path, max_files=1)
    t = _tools(reader)
    out = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entre"}))
    assert "hanya menerima 1 file" in out and "zip" in out and "laporan.pdf" in out and "slide.pptx" in out
    assert "Siap dikumpulkan" not in out and "plan_id" not in out
    assert ctx.bot_data["lms_sync"].store.get_state("submit_plan") is None
    assert not client.calls
    # choosing one file works
    one = run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entre", "files": [{"attachment": "slide"}]}))
    assert "Siap dikumpulkan" in one and "slide.pptx" in one and "laporan.pdf" not in one


def test_files_by_drive_path_and_per_file_limits(tmp_path):
    client = MultiClient(_rules_item(max_files=3, id=21, **{}))
    ctx, reader, _ = _setup(tmp_path, client, drive_files={**FILES, "courses/entrepreneur/a.exe": b"MZ" + b"c" * 9})
    t = _tools(reader)
    spec = [{"source": "drive", "drive_path": "courses/entrepreneur/laporan.pdf"},
            {"source": "drive", "drive_path": "courses/entrepreneur/a.exe"}]
    bad = run(t["lms_tugas_cek"].handler(ctx, {"task": "entre", "files": spec}))
    assert bad.startswith("Tidak bisa dikumpulkan") and "a.exe" in bad and "tidak diizinkan" in bad
    big = _rules_item(max_files=3, id=21)
    big["configs"].append({"subtype": "assignsubmission", "plugin": "file", "name": "maxsubmissionsizebytes", "value": "50"})
    client2 = MultiClient(big)
    ctx2, reader2, _ = _setup(tmp_path / "x", client2, drive_files=FILES)
    out = run(_tools(reader2)["lms_tugas_cek"].handler(ctx2, {"task": "entre", "files": spec[:1] + [
        {"source": "drive", "drive_path": "courses/entrepreneur/slide.pptx"}]}))
    assert "slide.pptx" in out and "melebihi batas" in out


def test_check_submission_count_and_duplicate_names():
    rules = sub.parse_rules(_rules_item(max_files=2))
    st = sub.SubmissionState()
    three = sub.SubmitSource("file", "a.pdf", 5, "", (("a.pdf", 5), ("b.pdf", 5), ("c.pdf", 5)))
    assert any("hanya menerima 2 file" in r for r in sub.check_submission(rules, st, three, NOW_TS))
    dup = sub.SubmitSource("file", "a.pdf", 5, "", (("a.pdf", 5), ("A.pdf", 5)))
    assert any("nama yang sama" in r for r in sub.check_submission(rules, st, dup, NOW_TS))


def test_discovers_drive_folder_when_nothing_attached(tmp_path):
    client = MultiClient(_rules_item(id=21))
    ctx, reader, _ = _setup(tmp_path, client, drive_files={"courses/entrepreneur/laporan.pdf": b"%PDF" + b"a" * 9})
    out = run(_tools(reader)["lms_tugas_cek"].handler(ctx, {"task": "uas entre"}))
    assert "Siap dikumpulkan" in out and "courses/entrepreneur/laporan.pdf" in out

    client = MultiClient(_rules_item(id=21))
    ctx, reader, _ = _setup(tmp_path / "two", client, drive_files=FILES)
    out = run(_tools(reader)["lms_tugas_cek"].handler(ctx, {"task": "uas entre"}))
    assert "Siap dikumpulkan" not in out and "laporan.pdf" in out and "slide.pptx" in out
    assert "Jangan minta unggah ulang" in out


def test_unsaved_recent_attachments_use_telegram_and_nothing_found_asks(tmp_path):
    client = MultiClient(_rules_item(id=21))
    ctx, reader, rec = _setup(tmp_path, client)
    rec.put(7, file_id="TG1", kind="document", name="laporan.pdf", size=64)
    rec.put(7, file_id="TG2", kind="document", name="slide.pptx", size=64)
    t = _tools(reader)
    pid = _plan_id(run(t["lms_tugas_cek"].handler(ctx, {"task": "uas entre"})))
    assert run(t["lms_tugas_kumpul"].handler(ctx, {"plan_id": pid})).startswith("Berhasil")
    assert [n for n, _ in client.uploaded] == ["laporan.pdf", "slide.pptx"]
    ctx2, reader2, _ = _setup(tmp_path / "empty", MultiClient(_rules_item(id=21)))
    assert "Tidak ada file terlampir" in run(_tools(reader2)["lms_tugas_cek"].handler(ctx2, {"task": "entre"}))


def test_ambiguous_task_still_asks(tmp_path):
    client, ctx, reader, _ = _two_saved(tmp_path)
    out = run(_tools(reader)["lms_tugas_cek"].handler(ctx, {"task": "uas"}))
    assert "beberapa tugas" in out and "Entrepreneur" in out and "Data Mining" in out


def test_registry_shows_card_with_both_files_and_submits_nothing(tmp_path):
    client, ctx, reader, _ = _two_saved(tmp_path)
    reg = ToolRegistry()
    for tool in build_submit_tools(reader):
        reg.register(tool)
    out = run(reg.get("lms_tugas_cek").handler(ctx, {"task": "kumpulkan ke uas entre"}))
    pid = _plan_id(out)
    res = run(reg.execute(ctx, "lms_tugas_kumpul", json.dumps({"plan_id": pid}),
                          deadline=time.monotonic() + 30, tool_timeout=5, output_chars=800))
    assert res.kind == "confirm"
    assert "laporan.pdf" in res.pending.summary and "slide.pptx" in res.pending.summary
    assert "UAS Entrepreneur" in res.pending.summary
    assert not client.calls and not client.uploaded


def test_current_attachment_reports_other_recent_files(tmp_path):
    client = MultiClient(_rules_item(id=21))
    ctx, reader, rec = _setup(tmp_path, client)
    rec.put(7, file_id="TG1", kind="document", name="laporan.pdf", size=64)
    rec.put(7, file_id="TG2", kind="document", name="slide.pptx", size=64)
    ctx.attachment = {"file_id": "TG2", "name": "slide.pptx", "size": 64}
    out = run(_tools(reader)["lms_tugas_cek"].handler(ctx, {"task": "entre"}))
    assert "1 lampiran lain" in out and "slide.pptx" in out
    plan = json.loads(ctx.bot_data["lms_sync"].store.get_state("submit_plan"))
    assert len(plan["files"]) == 1  # the second file is never added silently
