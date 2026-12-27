"""Several attachments per chat: list memory, request text, batch drive_upload, history row."""
from types import SimpleNamespace

from app.agent import context as chat_context
from app.agent import handlers
from app.uploads.recent import RecentAttachments
from tests.conftest import FakeMessage
from tests.test_upload_handlers import Env
from tests.upload_helpers import NOW, arun, make_pdf


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def put(r, chat=1, fid="f", name="", **kw):
    return r.put(chat, file_id=fid, kind="document", name=name or fid, **kw)


# ----------------------------------------------------------------- list unit tests
def test_items_accumulate_with_stable_increasing_indices():
    r = RecentAttachments(60, clock=Clock())
    a, b, c = put(r, fid="a"), put(r, fid="b"), put(r, fid="c")
    assert [i.index for i in r.items(1)] == [1, 2, 3]
    assert r.latest(1) is c and r.get(1) is c and len(r) == 1
    assert (a.index, b.index) == (1, 2)


def test_cap_drops_oldest_and_indices_are_not_reused():
    r = RecentAttachments(60, clock=Clock(), max_items=3)
    for fid in "abcde":
        put(r, fid=fid)
    assert [i.file_id for i in r.items(1)] == ["c", "d", "e"]
    assert [i.index for i in r.items(1)] == [3, 4, 5]


def test_ttl_is_per_item():
    c = Clock()
    r = RecentAttachments(60, clock=c)
    put(r, fid="old")
    c.t = 40
    put(r, fid="new")
    c.t = 70
    assert [i.file_id for i in r.items(1)] == ["new"]
    c.t = 101
    assert r.items(1) == [] and r.get(1) is None and len(r) == 0


def test_same_file_unique_id_is_deduped_and_keeps_saved_paths():
    r = RecentAttachments(60, clock=Clock())
    first = put(r, fid="a1", file_unique_id="u1")
    first.uploads["dokumen"] = "dokumen/x.pdf"
    again = put(r, fid="a2", file_unique_id="u1")  # Telegram may hand out a new file_id
    assert again is first and len(r.items(1)) == 1 and again.uploads
    put(r, fid="a1")  # without unique id the file_id decides
    assert len(r.items(1)) == 1
    put(r, fid="b", file_unique_id="u2")
    assert len(r.items(1)) == 2


def test_album_items_are_all_kept():
    r = RecentAttachments(60, clock=Clock())
    for n in range(3):
        put(r, fid=f"p{n}", file_unique_id=f"u{n}")
    assert len(r.items(1)) == 3


def test_find_by_index_name_and_all():
    r = RecentAttachments(60, clock=Clock())
    put(r, fid="a", name="Laporan Akhir.pdf")
    put(r, fid="b", name="slide-bab-2.pptx")
    put(r, fid="c", name="data.csv")
    idx = lambda sel: [i.index for i in r.find(1, sel)]  # noqa: E731
    assert idx(2) == [2] and idx("#3") == [3] and idx("1") == [1]
    assert idx("ppt") == [2] and idx("laporan akhir") == [1] and idx("data.csv") == [3]
    assert idx("semua") == [1, 2, 3] and idx("kedua") == [1, 2, 3]
    assert idx("nope") == [] and idx("") == [] and idx(9) == []


def test_clear_empties_the_list_and_restarts_numbering():
    r = RecentAttachments(60, clock=Clock())
    put(r, fid="a")
    put(r, fid="b")
    r.clear(1)
    assert r.items(1) == []
    assert put(r, fid="c").index == 1


def test_set_snippet_targets_the_matching_item():
    r = RecentAttachments(60, clock=Clock())
    put(r, fid="a")
    put(r, fid="b")
    r.set_snippet(1, "a", "isi a")
    assert [i.snippet for i in r.items(1)] == ["isi a", ""]


# ----------------------------------------------------------------- handler scenarios
async def _send(env, name, fid, caption=None, chat_id=1, size=None, group=None):
    data = make_pdf(f"isi {name}")
    env.drive.files[f"/file/bot/{fid}"] = data
    doc = SimpleNamespace(
        file_id=fid, file_unique_id="u-" + fid, file_name=name,
        file_size=size if size is not None else len(data), mime_type="application/pdf",
    )
    msg = FakeMessage(None, caption=caption, document=doc, chat_id=chat_id, message_id=30)
    if group:
        msg.media_group_id = group
    await handlers.agent_document(env.update(msg), env.context)


async def _say(env, text, chat_id=1):
    await handlers.agent_message(env.update(FakeMessage(text, chat_id=chat_id)), env.context)
    return env.runner.requests[-1], env.runner.ctxs[-1]


@arun
async def test_two_captionless_pdfs_then_text_lists_both_without_asking(tmp_path):
    env = Env(tmp_path)
    await _send(env, "Tugas Big Data.pdf", "p1")
    await _send(env, "Slide Hadoop.pdf", "p2")
    assert env.runner.requests == []  # no caption, no agent call
    req, ctx = await _say(env, "yang ppt nya juga masukin")
    assert "1. nama: Tugas Big Data.pdf" in req.text and "2. nama: Slide Hadoop.pdf" in req.text
    assert req.text.count("belum disimpan") == 2
    assert ctx.recent.name == "Slide Hadoop.pdf"


@arun
async def test_save_all_stores_three_files_with_three_paths(tmp_path):
    env = Env(tmp_path, args={"files": ["semua"], "folder": "dokumen"})
    for n in range(3):
        await _send(env, f"berkas-{n}.pdf", f"p{n}")
    await _say(env, "simpan semua ke Drive")
    out = env.runner.outputs[-1]
    assert out.startswith("Tersimpan 3 dari 3 file:")
    for n in range(3):
        assert f"dokumen/berkas-{n}.pdf" in out
    assert len(env.drive.uploads) == 3
    assert "kirim balik" not in out  # rule lives in behavior_rules, not tool output
    # the next text shows each saved path as status
    env.runner.args = None
    req, _ = await _say(env, "udah?")
    assert req.text.count("sudah disimpan ke dokumen/berkas-") == 3


@arun
async def test_select_by_name_saves_only_that_file(tmp_path):
    env = Env(tmp_path, args={"files": ["slide"], "folder": "dokumen"})
    await _send(env, "laporan.pdf", "p1")
    await _send(env, "slide-hadoop.pdf", "p2")
    await _say(env, "yang slide aja")
    assert [u["params"]["path"] for u in env.drive.uploads] == ["dokumen/slide-hadoop.pdf"]
    env.runner.args = {"files": ["tidak ada"], "folder": "dokumen"}
    await _say(env, "yang lain")
    assert "tidak ditemukan" in env.runner.outputs[-1] and "1. laporan.pdf" in env.runner.outputs[-1]


@arun
async def test_batch_partial_failure_reports_each_file(tmp_path):
    env = Env(tmp_path, args={"files": ["semua"], "folder": "dokumen"})
    await _send(env, "a.pdf", "p1")
    await _send(env, "b.pdf", "p2")
    env.drive.files.pop("/file/bot/p1")  # the first file is gone from Telegram
    await _say(env, "simpan semua")
    out = env.runner.outputs[-1]
    assert out.startswith("Tersimpan 1 dari 2 file:")
    assert "dokumen/b.pdf" in out and "1. a.pdf:" in out
    saved = {i.name: bool(i.uploads) for i in env.recent.items(1)}
    assert saved == {"a.pdf": False, "b.pdf": True}


@arun
async def test_batch_without_clear_folder_asks_once(tmp_path):
    env = Env(tmp_path, args={"files": ["semua"]})
    await _send(env, "a.pdf", "p1")
    await _send(env, "b.pdf", "p2")
    await _say(env, "simpan semua")
    out = env.runner.outputs[-1]
    assert out.startswith("Tersimpan 0 dari 2 file:") and env.drive.uploads == []
    assert out.count("tanyakan satu pertanyaan singkat") == 1


@arun
async def test_success_has_followup_hint_and_no_send_back_offer(tmp_path):
    env = Env(tmp_path, args={"title": "tugas big data", "folder": "dokumen"})
    await _send(env, "tugas.pdf", "p1")
    await _say(env, "simpan ke drive")
    out = env.runner.outputs[-1]
    assert "Jangan tawarkan" not in out and "kirim balik" not in out  # moved to behavior_rules
    assert "Mau saya kirim" not in out


@arun
async def test_captionless_document_leaves_compact_history_row(tmp_path):
    env = Env(tmp_path)
    await _send(env, "Tugas </x> Big Data.pdf", "p1")
    rows = chat_context.recent(env.store, NOW, 5, 24)
    assert len(rows) == 1 and rows[0]["role"] == "user"
    assert rows[0]["content"].startswith("Diterima file: Tugas ")
    assert "<" not in rows[0]["content"] and "isi " not in rows[0]["content"]
    assert len(rows[0]["content"]) < 120


@arun
async def test_no_history_row_when_uploads_are_off(tmp_path):
    env = Env(tmp_path, uploads=False)
    await _send(env, "a.pdf", "p1")
    assert chat_context.recent(env.store, NOW, 5, 24) == []


@arun
async def test_album_documents_are_all_remembered(tmp_path):
    env = Env(tmp_path)
    for n in range(3):
        await _send(env, f"f{n}.pdf", f"p{n}", group="g9")
    assert [i.name for i in env.recent.items(1)] == ["f0.pdf", "f1.pdf", "f2.pdf"]


@arun
async def test_new_chat_clears_the_whole_list(tmp_path):
    env = Env(tmp_path)
    await _send(env, "a.pdf", "p1")
    await _send(env, "b.pdf", "p2")
    await handlers.new_chat_command(env.update(FakeMessage("/baru")), env.context)
    req, ctx = await _say(env, "file tadi")
    assert env.recent.items(1) == [] and ctx.recent is None and "lampiran-terbaru" not in req.text


@arun
async def test_snippet_only_for_named_or_latest_two_items(tmp_path):
    env = Env(tmp_path)
    for n in range(4):
        await _send(env, f"dok{n}.pdf", f"p{n}")
        env.recent.items(1)[-1].snippet = f"ISI-{n}"
    req, _ = await _say(env, "simpan ke drive")
    assert "ISI-3" in req.text and "ISI-2" in req.text and "ISI-1" not in req.text
    req, _ = await _say(env, "isi dok0 apa")
    assert "ISI-0" in req.text and "ISI-3" not in req.text
