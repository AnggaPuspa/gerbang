"""LMS submit to an assignment with file + online text enabled (Moodle 5.0).

Moodle's mod_assign_save_submission runs save() of every enabled plugin. The online
text plugin reads $data->onlinetext_editor, so a file-only plugindata made it insert a
NULL format into a NOT NULL column ("Error writing to database"). The fake server below
reproduces that rejection.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agent.guards import ToolRecord
from app.agent.trace import build_lines
from app.agent.tools import ToolContext
from app.agent.tools_lms_submit import build_submit_tools
from app.drive.reader import DriveReader
from app.lms import submit as sub
from app.lms.client import ALLOWED_FUNCTIONS, WRITE_FUNCTIONS, LmsApiError, LmsNetworkError
from app.lms.models import Assignment, Course
from app.lms.store import LmsStore
from app.uploads.recent import RECENT_KEY, RecentAttachments
from tests.test_phase6_lms import NOW, NOW_TS, FakeBot, _item, _plan_id, run

TECHNO = Assignment("assign:21", 2, "Entrepreneur", "SOAL UAS", NOW_TS + 86400)
BUG = "Error writing to database"


def _config(text_enabled: bool, max_files: int = 20, final: bool = False):
    item = _item(id=21, course=2, submissiondrafts=1 if final else 0)
    item["configs"] = [
        {"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "1"},
        {"subtype": "assignsubmission", "plugin": "file", "name": "maxfilesubmissions", "value": str(max_files)},
        {"subtype": "assignsubmission", "plugin": "file", "name": "maxsubmissionsizebytes", "value": "1048576"},
        {"subtype": "assignsubmission", "plugin": "onlinetext", "name": "enabled", "value": "1" if text_enabled else "0"},
    ]
    return item


class FakeMoodle:
    """Moodle double: draft area, save rules of the file and online text plugins, status."""

    def __init__(self, item, text="", text_format=1, status="new", reject_upload=None, reject_status=None):
        self.item = item
        self.text_enabled = any(
            c["plugin"] == "onlinetext" and c["value"] == "1" for c in item["configs"]
        )
        self.text, self.text_format = text, text_format
        self.status_value = status
        self.reject_upload = reject_upload
        self.reject_status = reject_status
        self.save_warnings: list = []
        self.save_error = None
        self.save_params: list = []
        self.calls: list[str] = []
        self.draft: list[tuple[str, int]] = []
        self.files: list[tuple[str, int]] = []
        self.next_item = 900
        self.persist = True  # False: save returns [] but nothing is stored

    async def assignments(self, ids):
        return [self.item]

    async def upload_draft(self, fh, filename, itemid=0):
        self.calls.append("upload")
        if self.reject_upload:
            raise self.reject_upload
        self.draft.append((filename, len(fh.read())))
        return 555

    async def call_write(self, function, params=None):
        self.calls.append(function)
        if function == "core_files_get_unused_draft_itemid":
            self.next_item += 1
            return {"itemid": self.next_item}
        if function == "mod_assign_submit_for_grading":
            self.status_value = "submitted"
            return []
        assert function == "mod_assign_save_submission", function
        self.save_params.append(params)
        if self.save_error:
            raise self.save_error
        data = params["plugindata"]
        if self.text_enabled:
            editor = data.get("onlinetext_editor")
            if not isinstance(editor, dict) or editor.get("format") is None:
                raise LmsApiError("dml_write_exception", BUG)  # the real failure
            self.text, self.text_format = editor["text"], editor["format"]
        if self.save_warnings:
            return self.save_warnings
        if self.persist:
            if "files_filemanager" in data:
                self.files = list(self.draft)
            self.status_value = "draft"
        return []

    async def submission_status(self, assign_id):
        self.calls.append("status")
        if self.reject_status and self.save_params:  # only the read after the save fails
            raise self.reject_status
        files = [{"filename": n, "filesize": s} for n, s in self.files]
        plugins = [{"type": "file", "fileareas": [{"area": "submission_files", "files": files}]}]
        if self.text_enabled:
            plugins.append({
                "type": "onlinetext",
                "editorfields": [{"name": "onlinetext", "description": "Online text",
                                  "text": self.text, "format": self.text_format}],
            })
        return {"lastattempt": {"locked": False, "canedit": True, "submission": {
            "status": self.status_value, "timemodified": NOW_TS, "plugins": plugins}}}


FILES = {
    "courses/entrepreneur/laporan.pdf": b"%PDF" + b"a" * 40,
    "courses/entrepreneur/slide.pdf": b"%PDF" + b"b" * 70,
}


def _env(tmp_path, client, names=("laporan.pdf",)):
    root = tmp_path / "drive"
    for rel, data in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    reader = DriveReader(str(root), send_max_bytes=10 * 1024 * 1024)
    store = LmsStore(":memory:")
    store.replace_assignments([TECHNO])
    store.replace_courses([Course(2, "TECHNO", "Entrepreneur")])
    sync = SimpleNamespace(store=store, client=client, config=SimpleNamespace())
    rec = RecentAttachments(3600)
    ctx = ToolContext({"lms_sync": sync, RECENT_KEY: rec}, FakeBot(b"%PDF" + b"z" * 60), 7, NOW, "chat")
    for n in names:
        item = rec.put(7, file_id="id-" + n, kind="document", name=n, size=44)
        item.uploads["courses/entrepreneur"] = f"courses/entrepreneur/{n}"
    tools = {t.name: t for t in build_submit_tools(reader)}
    return ctx, tools


def _submit(tmp_path, client, names=("laporan.pdf",)):
    ctx, tools = _env(tmp_path, client, names)
    cek = run(tools["lms_tugas_cek"].handler(ctx, {"task": "soal uas"}))
    assert "Siap dikumpulkan" in cek, cek
    return ctx, tools, cek, run(tools["lms_tugas_kumpul"].handler(ctx, {"plan_id": _plan_id(cek)}))


# ------------------------------------------------------------------ the fix
@pytest.mark.parametrize("names", [("laporan.pdf",), ("laporan.pdf", "slide.pdf")])
def test_file_with_onlinetext_enabled_sends_valid_editor_part(tmp_path, names):
    client = FakeMoodle(_config(text_enabled=True))
    _, _, _, res = _submit(tmp_path, client, names)
    assert res.startswith("Berhasil"), res
    assert len(client.save_params) == 1
    data = client.save_params[0]["plugindata"]
    assert data["files_filemanager"] == 555
    assert data["onlinetext_editor"] == {"text": "", "format": 1, "itemid": 901}  # from the allocator
    assert data["onlinetext_editor"]["itemid"] != data["files_filemanager"]  # never share the draft
    assert [n for n, _ in client.files] == list(names)  # confirmed by the status read back
    assert client.calls[-1] == "status"


def test_fake_server_reproduces_the_bug_for_the_old_payload():
    client = FakeMoodle(_config(text_enabled=True))
    with pytest.raises(LmsApiError) as err:
        run(client.call_write("mod_assign_save_submission",
                              {"assignmentid": 21, "plugindata": {"files_filemanager": 555}}))
    assert BUG in err.value.detail


def test_old_payload_failure_is_reported_as_save_step_without_claiming_success(tmp_path):
    client = FakeMoodle(_config(text_enabled=True))
    client.save_error = LmsApiError("dml_write_exception", BUG)
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=simpan_pengumpulan)")
    assert BUG in res and "Tidak ada klaim berhasil" in res
    assert not res.startswith("Berhasil")


def test_file_only_assignment_payload_is_unchanged(tmp_path):
    client = FakeMoodle(_config(text_enabled=False))
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Berhasil"), res
    assert client.save_params[0] == {"assignmentid": 21, "plugindata": {"files_filemanager": 555}}
    assert "core_files_get_unused_draft_itemid" not in client.calls


def test_existing_online_text_is_carried_back_not_erased(tmp_path):
    html = "<p>Jawaban <b>saya</b></p>"
    client = FakeMoodle(_config(text_enabled=True), text=html, text_format=1, status="draft")
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Berhasil"), res
    editor = client.save_params[0]["plugindata"]["onlinetext_editor"]
    assert editor["text"] == html and editor["format"] == 1
    assert client.text == html  # still stored after the file submission


def test_existing_text_keeps_its_format(tmp_path):
    client = FakeMoodle(_config(text_enabled=True), text="halo", text_format=2, status="draft")
    _submit(tmp_path, client)
    assert client.save_params[0]["plugindata"]["onlinetext_editor"]["format"] == 2


@pytest.mark.parametrize("marker", ["@@PLUGINFILE@@/a.png", "https://lms.example/webservice/pluginfile.php/1/a.png"])
def test_text_with_embedded_files_is_not_overwritten(tmp_path, marker):
    client = FakeMoodle(_config(text_enabled=True), text=f'<p><img src="{marker}"></p>', status="draft")
    ctx, tools = _env(tmp_path, client)
    out = run(tools["lms_tugas_cek"].handler(ctx, {"task": "soal uas"}))
    assert "Tidak bisa dikumpulkan" in out and "tersemat" in out
    assert "plan_id" not in out
    assert not client.save_params and "upload" not in client.calls


def test_perform_submit_refuses_embedded_text_before_uploading():
    client = FakeMoodle(_config(text_enabled=True))
    rules = sub.parse_rules(_config(text_enabled=True))
    state = sub.SubmissionState(text="<img src='@@PLUGINFILE@@/a.png'>", text_embedded=True)
    res = run(_perform_refused(client, rules, state))
    assert not res.ok and res.step == "simpan_pengumpulan"
    assert not client.calls


async def _perform_refused(client, rules, state):
    async def opener(i):
        raise AssertionError("must not open files")

    return await sub.perform_submit(client, rules, sub.SubmitSource("file", "a.pdf", 5), None, opener, state)


def test_text_only_submission_is_unchanged(tmp_path):
    item = _config(text_enabled=True)
    item["configs"][0]["value"] = "0"  # text-only assignment
    client = FakeMoodle(item)
    ctx, tools = _env(tmp_path, client)
    cek = run(tools["lms_tugas_cek"].handler(ctx, {"task": "soal uas", "source": "text", "text": "jawaban saya"}))
    res = run(tools["lms_tugas_kumpul"].handler(ctx, {"plan_id": _plan_id(cek)}))
    assert res.startswith("Berhasil"), res
    assert client.save_params[0] == {
        "assignmentid": 21,
        "plugindata": {"onlinetext_editor": {"text": "jawaban saya", "format": 1, "itemid": 901}},
    }


# ----------------------------------------------------------- honest failures
def test_save_warning_is_a_failure_at_the_save_step(tmp_path):
    client = FakeMoodle(_config(text_enabled=True))
    client.save_warnings = [{"warningcode": "couldnotsavesubmission", "message": "Submission is empty."}]
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=simpan_pengumpulan)")
    assert "Submission is empty." in res and client.calls[-1] == "mod_assign_save_submission"


def test_status_not_confirming_is_a_failure_at_the_verify_step(tmp_path):
    client = FakeMoodle(_config(text_enabled=True))
    client.persist = False
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=verifikasi_status)")
    assert "belum menunjukkan" in res


def test_unreadable_status_after_save_is_not_a_success(tmp_path):
    client = FakeMoodle(_config(text_enabled=True), reject_status=LmsNetworkError("down"))
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=verifikasi_status)")
    assert "belum terkonfirmasi" in res


def test_upload_failure_is_the_upload_step_and_nothing_is_saved(tmp_path):
    client = FakeMoodle(_config(text_enabled=True), reject_upload=LmsNetworkError("down"))
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=unggah_draft)")
    assert not client.save_params


def test_lost_online_text_after_save_is_reported(tmp_path):
    client = FakeMoodle(_config(text_enabled=True), text="<p>lama</p>", status="draft")
    real = client.call_write

    async def wipes(function, params=None):
        out = await real(function, params)
        if function == "mod_assign_save_submission":
            client.text = ""
        return out

    client.call_write = wipes
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=verifikasi_status)") and "teks online" in res


def test_error_detail_is_sanitized(tmp_path):
    client = FakeMoodle(_config(text_enabled=True))
    client.save_error = LmsApiError("x", "bad https://lms.example/x?token=SECRET123abc\nnext" + "y" * 400)
    _, _, _, res = _submit(tmp_path, client)
    assert "SECRET123" not in res and "https://" not in res and "\n" not in res
    assert len(res) < 400


# ------------------------------------------------------------- trace, client
def _rec(name, text, kind="result", args='{"plan_id": "abcdefghij"}'):
    return ToolRecord(name, kind, text, True, args)


@pytest.mark.parametrize(
    "step", ["unggah_draft", "simpan_pengumpulan", "kirim_final", "verifikasi_status"]
)
def test_trace_marks_failed_step_without_secrets(step):
    text = f"Belum berhasil (langkah={step}). LMS menolak: token=SECRET https://x/y?wstoken=ABC"
    (line,) = build_lines([_rec("lms_tugas_kumpul", text)])
    assert "gagal" in line and f"langkah={step}" in line
    assert "SECRET" not in line and "http" not in line and "wstoken" not in line


def test_trace_marks_success_and_other_refusals():
    (ok,) = build_lines([_rec("lms_tugas_kumpul", "Berhasil. Tercatat di LMS: status draft")])
    assert "berhasil" in ok and "gagal" not in ok
    (gone,) = build_lines([_rec("lms_tugas_kumpul", "Rencana pengumpulan tidak ditemukan")])
    assert "gagal" in gone


def test_allowlist_unchanged_and_allocator_is_write_only():
    assert "core_files_get_unused_draft_itemid" in WRITE_FUNCTIONS
    assert "core_files_get_unused_draft_itemid" not in ALLOWED_FUNCTIONS
    assert WRITE_FUNCTIONS == {
        "core_files_get_unused_draft_itemid", "mod_assign_save_submission", "mod_assign_submit_for_grading",
    }


def test_confirmation_card_is_unchanged_for_file_and_text_assignment(tmp_path):
    client = FakeMoodle(_config(text_enabled=True))
    ctx, tools = _env(tmp_path, client)
    pid = _plan_id(run(tools["lms_tugas_cek"].handler(ctx, {"task": "soal uas"})))
    card = tools["lms_tugas_kumpul"].confirm_summary(ctx, {"plan_id": pid})
    assert card.splitlines()[0] == "Kumpulkan tugas ke LMS?"
    assert "Aksi: Simpan/perbarui pengumpulan di LMS" in card
    assert "laporan.pdf" in card and not client.save_params and "upload" not in client.calls


def test_final_step_failure_is_labelled(tmp_path):
    client = FakeMoodle(_config(text_enabled=True, final=True))
    real = client.call_write

    async def final_rejects(function, params=None):
        if function == "mod_assign_submit_for_grading":
            return [{"message": "Cannot submit"}]
        return await real(function, params)

    client.call_write = final_rejects
    _, _, _, res = _submit(tmp_path, client)
    assert res.startswith("Belum berhasil (langkah=kirim_final)") and "Cannot submit" in res
