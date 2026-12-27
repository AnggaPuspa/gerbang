import re

import pytest

from app.agent.tools import Risk
from app.agent.tools_upload import build_upload_tools, choose_folder, clean_folder
from app.uploads.recent import RecentAttachments
from tests.upload_helpers import JPEG, FakeDrive, arun, settings, tool_ctx

TS = re.compile(r"\d{4}-\d{2}-\d{2}|\d{8}|tg\d+|\d{2}[:.]\d{2}")


def setup(size=None, **item_kw):
    d = FakeDrive()
    d.files["/file/bot/fid"] = JPEG
    up = d.uploader()
    tool = build_upload_tools(up, settings())[0]
    store = RecentAttachments(600)
    kw = dict(file_id="fid", kind="photo", mime="image/jpeg", name="", size=size or len(JPEG), caption="", snippet="")
    kw.update(item_kw)
    item = store.put(1, **kw)
    bot_data = {"recent_attachments": store}
    return d, tool, tool_ctx(d.bot(), bot_data, recent=item), item, bot_data


def test_tool_metadata():
    _, tool, *_ = setup()
    assert tool.name == "drive_upload" and tool.risk is Risk.WRITE and tool.group == "drive"


@arun
async def test_contextual_name_and_course_keyword_folder():
    d, tool, ctx, *_ = setup()
    out = await tool.handler(ctx, {"title": "Slide Big Data Arsitektur Hadoop", "folder": ""})
    assert d.uploads[0]["params"]["path"] == "courses/slide-big-data-arsitektur-hadoop.jpg"
    assert "Tersimpan di Drive: courses/slide-big-data-arsitektur-hadoop.jpg" in out
    assert not TS.search(d.uploads[0]["params"]["path"])
    assert d.uploads[0]["body"] == JPEG


@arun
async def test_personal_doc_folder_and_final_path_from_server():
    d, tool, ctx, *_ = setup()
    d.status_name = "renamed"
    d.upload_json = {"status": "renamed", "path": "dokumen/bukti-pembayaran-ukt-ganjil-2.jpg",
                     "requested_path": "dokumen/bukti-pembayaran-ukt-ganjil.jpg",
                     "name": "bukti-pembayaran-ukt-ganjil-2.jpg", "size": 1}
    out = await tool.handler(ctx, {"title": "Bukti pembayaran UKT ganjil"})
    assert d.uploads[0]["params"]["path"] == "dokumen/bukti-pembayaran-ukt-ganjil.jpg"
    assert "dokumen/bukti-pembayaran-ukt-ganjil-2.jpg" in out and "akhiran" in out


@arun
async def test_known_course_folder(tmp_path):
    import sqlite3

    db = tmp_path / "bridge.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE files (bank_id TEXT, rel_path TEXT, status TEXT)")
    c.execute("INSERT INTO files VALUES ('courses','Big Data/a.pdf','synced')")
    c.commit(); c.close()
    d = FakeDrive(); d.files["/file/bot/fid"] = JPEG
    tool = build_upload_tools(d.uploader(), settings(bridge_db_path=str(db)))[0]
    store = RecentAttachments(600)
    item = store.put(1, file_id="fid", kind="photo", mime="image/jpeg", size=len(JPEG))
    await tool.handler(tool_ctx(d.bot(), {}, recent=item), {"title": "catatan rapat Big Data minggu ini"})
    # LMS off: an existing folder is never a reason to choose a course
    assert d.uploads[0]["params"]["path"].startswith("notes/")


@arun
async def test_explicit_folder_wins_and_protected_rejected():
    d, tool, ctx, *_ = setup()
    await tool.handler(ctx, {"title": "foto kuliah big data", "folder": "dokumen/pribadi"})
    assert d.uploads[0]["params"]["path"].startswith("dokumen/pribadi/")
    for bad in ["courses/_lms", "courses/_lms/x", "../etc", "a/../b", ".git", "state", "x/.hidden", "a:b", "data.db"]:
        d2, tool2, ctx2, *_ = setup()
        out = await tool2.handler(ctx2, {"title": "judul bebas saja", "folder": bad})
        assert "tidak valid" in out and not d2.uploads, bad


@arun
async def test_ambiguous_asks_and_does_not_upload():
    d, tool, ctx, *_ = setup()
    out = await tool.handler(ctx, {"title": "pemandangan gunung pagi"})
    assert "Tanyakan" in out and not d.uploads


@arun
async def test_user_filename_respected_generic_original_renamed():
    d, tool, ctx, item, _ = setup(kind="document", mime="application/pdf", name="Document (1).pdf")
    await tool.handler(ctx, {"title": "laporan akhir", "filename": "laporan-uas.pdf", "folder": "courses"})
    assert d.uploads[0]["params"]["path"] == "courses/laporan-uas.pdf"
    d, tool, ctx, item, _ = setup(kind="document", mime="application/pdf", name="Document (1).pdf")
    await tool.handler(ctx, {"title": "Pedoman Tugas Akhir Example 2026", "folder": "courses"})
    assert d.uploads[0]["params"]["path"] == "courses/pedoman-tugas-akhir-example-2026.pdf"


@arun
async def test_clean_original_name_kept():
    d, tool, ctx, *_ = setup(kind="document", mime="application/pdf", name="Modul Praktikum 3.pdf")
    await tool.handler(ctx, {"title": "apa saja", "folder": "courses"})
    assert d.uploads[0]["params"]["path"] == "courses/modul-praktikum-3.pdf"


@arun
async def test_idempotent_same_folder():
    d, tool, ctx, *_ = setup()
    a = await tool.handler(ctx, {"title": "foto kuliah big data", "folder": "dokumen"})
    b = await tool.handler(ctx, {"title": "foto kuliah big data", "folder": "dokumen"})
    assert len(d.uploads) == 1 and "Sudah tersimpan" in b and "dokumen/" in b
    await tool.handler(ctx, {"title": "foto kuliah big data", "folder": "notes"})
    assert len(d.uploads) == 2


@arun
async def test_no_attachment_and_too_big():
    d, tool, _, *_ = setup()
    out = await tool.handler(tool_ctx(d.bot(), {}), {"title": "x y z"})
    assert "Tidak ada lampiran" in out
    d, tool, ctx, *_ = setup(size=21 * 1024 * 1024)
    out = await tool.handler(ctx, {"title": "x y z", "folder": "dokumen"})
    assert "20 MB" in out and not d.uploads


@arun
async def test_recent_attachment_from_bot_data_used():
    d, tool, _ctx, item, bot_data = setup()
    out = await tool.handler(tool_ctx(d.bot(), bot_data), {"title": "foto tugas kuliah", "folder": ""})
    assert "Tersimpan di Drive" in out and len(d.uploads) == 1


@arun
async def test_server_errors_are_indonesian():
    d, tool, ctx, *_ = setup()
    d.upload_status = 403
    d.upload_json = {"error": "upload_disabled", "message": "m"}
    out = await tool.handler(ctx, {"title": "foto tugas kuliah"})
    assert out.startswith("Gagal mengunggah ke Drive") and "dimatikan" in out


def test_choose_folder_rules():
    assert choose_folder(["materi pertemuan 3"], "a.pdf", []) == "courses"
    assert choose_folder(["catatan harian"], "a.pdf", []) == "notes"
    assert choose_folder(["x"], "a.md", []) == "notes"
    assert choose_folder(["struk belanja"], "a.jpg", []) == "dokumen"
    assert choose_folder(["x", "tugas kalkulus"], "a.jpg", []) == "courses"
    assert choose_folder(["Kecerdasan Buatan"], "a.jpg", ["kecerdasan-buatan"]) == "courses/kecerdasan-buatan"
    assert choose_folder(["foto kucing"], "a.jpg", []) is None


def test_clean_folder():
    assert clean_folder("/courses/big-data/") == "courses/big-data"
    assert clean_folder("") == "" and clean_folder("a b/c_d.e") == "a b/c_d.e"
    assert clean_folder("COURSES/_LMS") is None
