"""Review fixes: attachment rows hold metadata only, failed /baru delete stays cleared,
primer output is order-stable, the first-read wait happens once."""
import asyncio
import sqlite3

from app.agent.primer_cache import PrimerCache, format_profile
from app.store_attachments import AttachmentRows
from app.uploads.recent import RecentAttachments
from tests.test_primer_cache import Clock, FakeReader
from tests.test_session_attachments import Time, make, put


def test_persisted_rows_carry_no_snippet_or_caption(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    item = put(r, "a", "tugas.pdf", snippet="ISI RAHASIA", caption="KETERANGAN")
    assert item.snippet == "ISI RAHASIA" and r.items(1)[0].caption == "KETERANGAN"
    r.touch(item)
    row = sqlite3.connect(str(tmp_path / "bot.db")).execute(
        "SELECT name, size, caption, snippet FROM session_attachment"
    ).fetchone()
    assert row[0] == "tugas.pdf" and row[2] == "" and row[3] == ""
    _, r2 = make(tmp_path / "bot.db", t)
    again = r2.items(1)[0]
    assert again.name == "tugas.pdf" and again.snippet == "" and again.caption == ""


class FailingRows(AttachmentRows):
    fail = True

    def delete_chat(self, chat_id, up_to=None):
        if self.fail:
            raise RuntimeError("db down")
        super().delete_chat(chat_id, up_to)


def test_failed_delete_on_clear_does_not_bring_items_back(tmp_path):
    from app.store import Store

    t = Time()
    rows = FailingRows(Store(str(tmp_path / "bot.db")))
    r = RecentAttachments(1800.0, clock=t.mono, wall=t.wall, rows=rows)
    put(r, "a", "a.pdf")
    r.clear(1)
    assert r.items(1) == []
    rows.fail = False
    put(r, "b", "b.pdf")  # a later write retries the delete
    assert [i.name for i in r.items(1)] == ["b.pdf"]
    r2 = RecentAttachments(1800.0, clock=t.mono, wall=t.wall, rows=rows)
    assert [i.name for i in r2.items(1)] == ["b.pdf"]


def test_clear_retry_keeps_rows_written_after_the_clear(tmp_path):
    from app.store import Store

    t = Time()
    rows = FailingRows(Store(str(tmp_path / "bot.db")))
    r = RecentAttachments(1800.0, clock=t.mono, wall=t.wall, rows=rows)
    put(r, "a", "a.pdf")
    t.now += 5
    r.clear(1)
    t.now += 5
    put(r, "b", "b.pdf")  # retry fails again, new row is still saved
    put(r, "c", "c.pdf")
    rows.fail = False
    put(r, "d", "d.pdf")  # retry succeeds and removes only the old row
    r2 = RecentAttachments(1800.0, clock=t.mono, wall=t.wall, rows=rows)
    assert [i.name for i in r2.items(1)] == ["b.pdf", "c.pdf", "d.pdf"]


def test_primer_banks_and_profile_are_order_stable():
    async def go():
        a = PrimerCache(900, clock=Clock())
        b = PrimerCache(900, clock=Clock())
        await a.get(FakeReader(banks=("personal", "alfa"), facts=("Zeta", "Alfa fakta")))
        await b.get(FakeReader(banks=("alfa", "personal"), facts=("Alfa fakta", "Zeta")))
        assert a.banks == b.banks == ("alfa", "personal")
        assert a.profile == b.profile

    asyncio.run(go())
    assert format_profile(["b", "a"]) == format_profile(["a", "b"])


def test_first_read_wait_is_not_repeated():
    async def go():
        class Slow(FakeReader):
            async def discover_banks(self, force=False):
                await asyncio.sleep(0.3)
                return self.banks

        cache = PrimerCache(900, clock=Clock(), first_wait=0.05, fetch_timeout=5)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await cache.get(Slow())
        first = loop.time() - t0
        t1 = loop.time()
        await cache.get(Slow())
        assert first >= 0.04 and loop.time() - t1 < 0.03
        await asyncio.sleep(0.4)

    asyncio.run(go())
