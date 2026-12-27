from types import SimpleNamespace

from app.agent.tools_upload import build_upload_tools
from app.drive.reader import DriveReader
from app.lms.models import Course
from app.uploads.folder_choice import course_ref, match_course, pick_folder, refs_for_courses, route
from app.uploads.recent import RecentAttachments
from tests.upload_helpers import JPEG, NOW, FakeDrive, arun, settings, tool_ctx

LMS_COURSES = [
    Course(1, "CS23A0101", "CS23A0101 - Entrepreneur PAGI1 (2026 Ganjil)"),
    Course(2, "CS23A0200", "Data Mining Kelas A (2026 Ganjil)"),
    Course(3, "CS23A0300", "Big Data SORE1 (2026 Ganjil)"),
]
COURSES = refs_for_courses(LMS_COURSES, NOW)
SEM = "courses/2026-ganjil"


def pick(content=(), topic=(), name=(), explicit=""):
    return pick_folder(
        explicit=explicit, content_texts=list(content), topic_texts=list(topic),
        name_texts=list(name), courses=COURSES,
    )


def test_course_ref_strips_code_class_label_and_term():
    ref = course_ref("CS23A0101 - Entrepreneur PAGI1 2024/2025 Ganjil", "CS23A0101")
    assert ref.name == "entrepreneur" and ref.code == "cs23a0101" and ref.slug == "entrepreneur"
    assert COURSES[0].folder == f"{SEM}/entrepreneur"


def test_cover_course_beats_legacy_similar_folder():
    c = pick(content=["Laporan Akhir Entrepreneur Semester 5"], name=["laporan-datamining.pdf"])
    assert c.folder == f"{SEM}/entrepreneur" and c.source == "content"
    assert "Entrepreneur" in c.reason


def test_existing_folder_alone_is_never_a_reason():
    # legacy folders are not even an input of the router any more
    assert pick(content=["Laporan praktikum minggu ini"]) is None


def test_abbreviations_codes_and_typos_match():
    for text in ["tugas entre", "tugas entrepr", "laporan entreprenour", "kode CS23A0101 kelas A"]:
        found = match_course(text, COURSES)
        assert found and found[0].slug == "entrepreneur", text


def test_joined_and_spaced_names_match():
    assert match_course("laporan datamining", COURSES)[0].slug == "data-mining"
    assert match_course("laporan Data Mining", COURSES)[0].slug == "data-mining"


def test_short_unrelated_words_do_not_match():
    assert match_course("tech meeting hari ini", COURSES) is None


def test_ranking_content_then_topic_then_name():
    assert pick(content=["Entrepreneur"], topic=["Big Data"], name=["data-mining.pdf"]).source == "content"
    c = pick(content=["tanpa petunjuk"], topic=["bahas Big Data"], name=["data-mining.pdf"])
    assert c.source == "topic" and c.folder == f"{SEM}/big-data"
    assert pick(content=[""], topic=[], name=["data-mining.pdf"]).source == "name"


def test_explicit_folder_wins():
    c = pick(content=["Entrepreneur"], explicit="dokumen/pribadi")
    assert c.folder == "dokumen/pribadi" and c.source == "explicit"


def test_ambiguous_match_picks_nothing_and_lists_candidates():
    assert pick(content=["Data"]) is None
    r = route(explicit="", content_texts=["Data Mining dan Big Data"], topic_texts=[], name_texts=[],
              courses=COURSES)
    assert r.choice is None and {c.slug for c in r.candidates} == {"data-mining", "big-data"}


# ---------------------------------------------------------------- drive_upload
class Lms:
    def __init__(self):
        self.store = SimpleNamespace(list_courses=lambda: [
            Course(1, "CS23A0101", "CS23A0101 - Entrepreneur SORE2 (2026 Ganjil)"),
            Course(2, "CS23A0200", "Data Mining PAGI1 (2026 Ganjil)"),
        ])


def env(tmp_path, snippet="", name="laporan.pdf", rows=(), existing=("datamining",), lms=True, caption=""):
    root = tmp_path / "drive"
    for folder in existing:
        (root / "courses" / folder).mkdir(parents=True, exist_ok=True)
    root.mkdir(exist_ok=True)
    reader = DriveReader(str(root), send_max_bytes=1_000_000)
    d = FakeDrive(); d.files["/file/bot/fid"] = JPEG
    tool = build_upload_tools(d.uploader(), settings(), reader)[0]
    store = RecentAttachments(600)
    item = store.put(1, file_id="fid", kind="document", mime="image/jpeg", name=name,
                     size=len(JPEG), caption=caption, snippet=snippet)
    chat = SimpleNamespace(agent_turns_recent=lambda since, limit: [(r, t, 0) for r, t in rows])
    bot_data = {"recent_attachments": store, "store": chat}
    if lms:
        bot_data["lms_sync"] = Lms()
    return d, tool, tool_ctx(d.bot(), bot_data, recent=item), item


@arun
async def test_cover_entrepreneur_with_datamining_folder_goes_to_entrepreneur(tmp_path):
    d, tool, ctx, _ = env(tmp_path, snippet="LAPORAN Entrepreneur kelompok 3", name="laporan-datamining.pdf")
    out = await tool.handler(ctx, {"title": "Laporan data mining", "folder": ""})
    assert d.uploads[0]["params"]["path"].startswith(f"{SEM}/entrepreneur/")
    assert f"Folder: {SEM}/entrepreneur (" in out and "Entrepreneur" in out


@arun
async def test_only_existing_folder_is_not_chosen_without_clue(tmp_path):
    d, tool, ctx, _ = env(tmp_path, name="scan.pdf")
    out = await tool.handler(ctx, {"title": "Dokumen scan", "folder": ""})
    assert not d.uploads and "belum jelas" in out


@arun
async def test_course_words_without_course_ask_with_active_courses_listed(tmp_path):
    d, tool, ctx, _ = env(tmp_path, name="scan.pdf")
    out = await tool.handler(ctx, {"title": "Catatan tugas minggu ini", "folder": ""})
    assert not d.uploads
    assert "Mata kuliahnya belum jelas" in out and f"{SEM}/entrepreneur" in out and f"{SEM}/data-mining" in out


@arun
async def test_course_words_without_lms_courses_keep_general_bank(tmp_path):
    d, tool, ctx, _ = env(tmp_path, name="scan.pdf", lms=False)
    out = await tool.handler(ctx, {"title": "Catatan tugas minggu ini", "folder": ""})
    assert d.uploads[0]["params"]["path"].startswith("courses/") and "Folder: courses (umum" in out


@arun
async def test_conversation_topic_picks_course(tmp_path):
    d, tool, ctx, _ = env(tmp_path, name="scan.pdf", rows=[("user", "aku lagi ngerjain tugas data mining nih")])
    out = await tool.handler(ctx, {"title": "Hasil scan", "folder": ""})
    assert d.uploads[0]["params"]["path"].startswith(f"{SEM}/data-mining/")
    assert "topik percakapan" in out


@arun
async def test_scanned_pdf_without_snippet_falls_back_to_name(tmp_path):
    d, tool, ctx, _ = env(tmp_path, snippet="", name="Entrepreneur-bab2.pdf", existing=())
    out = await tool.handler(ctx, {"title": "Bab dua", "folder": ""})
    assert d.uploads[0]["params"]["path"].startswith(f"{SEM}/entrepreneur/")
    assert "nama file" in out


@arun
async def test_explicit_folder_without_conflict_is_kept(tmp_path):
    d, tool, ctx, _ = env(tmp_path, snippet="Entrepreneur")
    await tool.handler(ctx, {"title": "x laporan", "folder": "dokumen/arsip"})
    assert d.uploads[0]["params"]["path"].startswith("dokumen/arsip/")


@arun
async def test_model_folder_conflicting_with_cover_uses_content_folder(tmp_path):
    d, tool, ctx, item = env(tmp_path, snippet="Mata kuliah: Entrepreneur")
    out = await tool.handler(ctx, {"title": "Laporan akhir", "folder": "courses/datamining"})
    assert d.uploads[0]["params"]["path"].startswith(f"{SEM}/entrepreneur/")
    assert "bukan courses/datamining" in out
    # a later model-chosen legacy folder is not used for an active course: it goes to the semester folder
    out = await tool.handler(ctx, {"title": "Laporan akhir", "folder": "courses/datamining"})
    assert d.uploads[1]["params"]["path"].startswith(f"{SEM}/data-mining/")
    assert "struktur semester" in out


@arun
async def test_medium_conflict_asks_one_question_naming_both(tmp_path):
    d, tool, ctx, item = env(tmp_path, snippet="Laporan entreprenour")
    out = await tool.handler(ctx, {"title": "Laporan akhir", "folder": "courses/data-mining"})
    assert not d.uploads
    assert "courses/data-mining" in out and f"{SEM}/entrepreneur" in out
    await tool.handler(ctx, {"title": "Laporan akhir", "folder": "courses/data-mining"})
    assert d.uploads[0]["params"]["path"].startswith(f"{SEM}/data-mining/")


@arun
async def test_lms_off_existing_folders_never_pick_a_course(tmp_path):
    d, tool, ctx, _ = env(tmp_path, snippet="Laporan Datamining", lms=False)
    await tool.handler(ctx, {"title": "Laporan", "folder": ""})
    assert not d.uploads or "datamining" not in d.uploads[0]["params"]["path"].lower()


@arun
async def test_file_received_rows_and_bot_replies_are_not_topic(tmp_path):
    from app.agent.copy import DOC_ROW_TAG

    rows = [("user", f"{DOC_ROW_TAG} data-mining-bab1.pdf"), ("assistant", "File data-mining-bab1.pdf sudah kuterima")]
    d, tool, ctx, _ = env(tmp_path, name="scan.pdf", rows=rows)
    out = await tool.handler(ctx, {"title": "Hasil scan", "folder": "courses"})
    assert "topik percakapan" not in out
    d2, tool2, ctx2, _ = env(tmp_path, name="entrepreneur-uas.pdf", rows=rows)
    await tool2.handler(ctx2, {"title": "Uas", "folder": ""})
    assert d2.uploads[0]["params"]["path"].startswith(f"{SEM}/entrepreneur/")


@arun
async def test_folder_named_in_user_message_is_not_overridden(tmp_path):
    d, tool, ctx, _ = env(tmp_path, snippet="Mata kuliah: Entrepreneur")
    ctx.user_text = "simpan ke courses/datamining ya"
    out = await tool.handler(ctx, {"title": "Laporan akhir", "folder": "courses/datamining"})
    assert d.uploads[0]["params"]["path"].startswith("courses/datamining/")
    assert "Folder: courses/datamining (permintaan pengguna)" in out
