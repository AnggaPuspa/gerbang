"""Session attachments in SQLite (restart, TTL, /baru, dedupe, cap, v3 migration) and the
list on every turn type."""
import sqlite3
from types import SimpleNamespace

from app.agent import handlers
from app.store import SCHEMA_VERSION, Store
from app.store_attachments import AttachmentRows
from app.uploads.recent import RECENT_KEY, RecentAttachments
from tests.conftest import FakeMessage
from tests.test_multi_attachment import Clock, _say, _send
from tests.test_upload_handlers import Env, photo
from tests.upload_helpers import arun

TTL = 1800.0


class Time:
    """Shared fake clocks: ``mono`` for live items, ``wall`` for stored rows."""

    def __init__(self):
        self.now = 1_000_000.0

    def mono(self):
        return self.now - 1_000_000.0

    def wall(self):
        return self.now


def make(path, t, **kw):
    store = Store(str(path))
    rec = RecentAttachments(
        kw.pop("ttl", TTL), clock=t.mono, wall=t.wall, rows=AttachmentRows(store), **kw
    )
    return store, rec


def put(r, fid="f", name="", chat=1, **kw):
    return r.put(chat, file_id=fid, kind="document", name=name or fid, **kw)


def test_list_survives_a_restart_with_saved_status_and_numbering(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    a = put(r, "a", "tugas.pdf", size=2048, snippet="isi a", file_unique_id="ua")
    a.uploads["courses"] = "courses/tugas.pdf"
    r.touch(a)
    a.routing_checked = True
    r.touch(a)
    put(r, "b", "slide.pdf")
    store.close()

    t.now += 600  # redeploy within the TTL
    store2, r2 = make(tmp_path / "bot.db", t)
    items = r2.items(1)
    assert [i.name for i in items] == ["tugas.pdf", "slide.pdf"]
    assert items[0].uploads == {"courses": "courses/tugas.pdf"}
    assert items[0].routing_checked and items[0].snippet == "" and items[0].size == 2048
    assert [i.index for i in items] == [1, 2]
    assert round(r2.age(items[0])) == 600
    assert put(r2, "c", "baru.pdf").index == 3  # numbering continues
    store2.close()


def test_expired_items_are_not_returned_and_rows_are_purged_at_startup(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    put(r, "old")
    t.now += TTL - 100
    put(r, "new")
    store.close()
    t.now += 200  # "old" is now past the TTL, "new" is not
    store2, r2 = make(tmp_path / "bot.db", t)
    assert [i.file_id for i in r2.items(1)] == ["new"]
    left = store2._conn.execute("SELECT file_id FROM session_attachment").fetchall()
    assert [row["file_id"] for row in left] == ["new"]
    t.now += TTL
    store2.close()
    store3, r3 = make(tmp_path / "bot.db", t)
    assert r3.items(1) == []
    store3.close()


def test_clear_deletes_rows_for_that_chat_only(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    put(r, "a")
    put(r, "b", chat=2)
    r.clear(1)
    store.close()
    store2, r2 = make(tmp_path / "bot.db", t)
    assert r2.items(1) == [] and [i.file_id for i in r2.items(2)] == ["b"]
    assert put(r2, "z").index == 1  # numbering restarts after /baru
    store2.close()


def test_same_file_is_one_row_and_keeps_saved_paths_after_restart(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    a = put(r, "a1", "a.pdf", file_unique_id="u1")
    a.uploads["x"] = "x/a.pdf"
    r.touch(a)
    put(r, "a2", "a.pdf", file_unique_id="u1")
    assert store._conn.execute("SELECT COUNT(*) FROM session_attachment").fetchone()[0] == 1
    store.close()
    store2, r2 = make(tmp_path / "bot.db", t)
    assert len(r2.items(1)) == 1 and r2.items(1)[0].uploads == {"x": "x/a.pdf"}
    store2.close()


def test_cap_applies_to_rows_too(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t, max_items=3)
    for n in range(5):
        put(r, f"f{n}")
    rows = store._conn.execute("SELECT idx FROM session_attachment ORDER BY idx").fetchall()
    assert [row["idx"] for row in rows] == [3, 4, 5]
    store.close()


def test_a_broken_table_never_breaks_the_cache(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    store._conn.execute("DROP TABLE session_attachment")
    item = put(r, "a")
    r.touch(item)
    assert [i.file_id for i in r.items(1)] == ["a"]
    r.clear(1)
    store.close()


def test_no_file_bytes_or_secrets_columns(tmp_path):
    store = Store(str(tmp_path / "bot.db"))
    cols = [c["name"] for c in store._conn.execute("PRAGMA table_info(session_attachment)")]
    assert not {"data", "bytes", "content", "blob"} & set(cols)
    store.close()


def test_v3_database_gets_the_table_and_keeps_its_rows(tmp_path):
    path = str(tmp_path / "bot.db")
    store = Store(path)
    store._conn.execute("DROP TABLE session_attachment")
    store._conn.execute("INSERT INTO agent_turn (role, content, created_at) VALUES ('user','halo',1)")
    store._conn.execute("PRAGMA user_version=3")
    store._conn.commit()
    store.close()
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    conn.close()

    store2 = Store(path)
    assert store2._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 5
    assert store2._conn.execute("SELECT COUNT(*) FROM session_attachment").fetchone()[0] == 0
    assert store2._conn.execute("SELECT content FROM agent_turn").fetchone()[0] == "halo"
    store2.close()
    Store(path).close()  # reopening is a no-op


# ------------------------------------------------------------ list on every turn type
def persistent_env(tmp_path, t=None):
    env = Env(tmp_path)
    t = t or Time()
    env.recent = RecentAttachments(
        TTL, clock=t.mono, wall=t.wall, rows=AttachmentRows(env.store)
    )
    env.bot_data[RECENT_KEY] = env.recent
    return env


@arun
async def test_list_is_visible_on_text_document_caption_and_photo_turns(tmp_path):
    env = persistent_env(tmp_path)
    await _send(env, "Tugas Big Data.pdf", "p1")  # no caption: only remembered
    req, _ = await _say(env, "halo, ada file apa?")
    assert "lampiran-terbaru" in req.text and "Tugas Big Data.pdf" in req.text

    await _send(env, "Slide Hadoop.pdf", "p2", caption="ini apa?")
    doc_req = env.runner.requests[-1]
    assert "Tugas Big Data.pdf" in doc_req.text and "Slide Hadoop.pdf" in doc_req.text

    await handlers.agent_photo(env.update(photo("lihat ini")), env.context)
    photo_req = env.runner.requests[-1]
    assert photo_req.mime == "image/jpeg" and "lihat ini" in photo_req.text
    assert "Tugas Big Data.pdf" in photo_req.text and "Slide Hadoop.pdf" in photo_req.text


@arun
async def test_heavy_snippet_rule_holds_on_document_turn(tmp_path):
    env = persistent_env(tmp_path)
    for n in range(4):
        await _send(env, f"dok{n}.pdf", f"p{n}")
        env.recent.items(1)[-1].snippet = f"ISI-{n}"
    await _send(env, "lima.pdf", "p9", caption="simpan ke drive")
    text = env.runner.requests[-1].text
    assert text.count("ringkasan:") <= 2


@arun
async def test_restart_keeps_the_list_and_new_chat_deletes_it(tmp_path):
    t = Time()
    env = persistent_env(tmp_path, t)
    await _send(env, "Tugas Big Data.pdf", "p1")
    t.now += 300
    env2 = Env(tmp_path)  # same bot.db path: a fresh process
    env2.recent = RecentAttachments(TTL, clock=t.mono, wall=t.wall, rows=AttachmentRows(env2.store))
    env2.bot_data[RECENT_KEY] = env2.recent
    req, _ = await _say(env2, "file tadi mana?")
    assert "Tugas Big Data.pdf" in req.text and "5 menit lalu" in req.text

    await handlers.new_chat_command(env2.update(FakeMessage("/baru")), env2.context)
    assert env2.store._conn.execute("SELECT COUNT(*) FROM session_attachment").fetchone()[0] == 0
    req, _ = await _say(env2, "file tadi mana?")
    assert "lampiran-terbaru" not in req.text
