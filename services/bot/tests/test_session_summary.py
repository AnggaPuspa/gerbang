"""Session summary: deterministic extractor, bounded merge, compaction triggers, TTL, /baru, migration."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.agent import compaction, session_summary as ss
from app.agent import context as chat_context
from app.agent.trace import MARKER
from app.config import ConfigError, Settings
from app.store import SCHEMA_VERSION, Store

T0 = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)
URL = "https://bot.example.com/p/" + "A" * 40


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    yield s
    s.close()


def row(*lines, text="Sudah."):
    return ("assistant", f"{text}\n\n{MARKER}\n" + "\n".join(lines))


def pair(store, n, now, path=None, user=None):
    lines = (f"- drive_upload berhasil path={path or f'Laporan/f{n}.pdf'}",)
    chat_context.append(store, user or f"simpan {n}", "Sudah.", now, lines)


# ------------------------------------------------------------------ extractor
def test_extracts_paths_tasks_plans_decisions_preferences():
    rows = [
        ("user", "Mulai sekarang kirim ringkasan singkat saja\nhalo"),
        row("- drive_upload berhasil path=Laporan/a.pdf, Laporan/b.pdf"),
        row("- lms_tugas_cek berhasil plan=PLAN12345 tugas=UAS Techno"),
        row("- mcp_delete_path dibatalkan path=notes/x.md"),
        row("- mcp_move gagal path=a/old.md->b/new.md"),
        ("user", "jangan hapus file tanpa tanya"),
    ]
    items = ss.extract(rows)
    for want in (
        "berkas: Laporan/a.pdf", "berkas: Laporan/b.pdf", "tugas: UAS Techno", "plan: PLAN12345",
        "keputusan: mcp_delete_path dibatalkan notes/x.md", "berkas: a/old.md", "berkas: b/new.md",
        "preferensi: Mulai sekarang kirim ringkasan singkat saja", "preferensi: jangan hapus file tanpa tanya",
    ):
        assert want in items
    assert items[0] == "preferensi: jangan hapus file tanpa tanya"  # newest first


def test_legit_paths_survive_and_real_tokens_do_not():
    paths = [
        "kuliah/skripsi-bab-1.md",
        "kuliah/task-minggu-1.md",
        "catatan/risk-register.md",
        "kuliah/algoritma-dan-struktur-data-semester-3-pertemuan-ke-5.pdf",
    ]
    rows = [row(f"- drive_upload berhasil path={p}") for p in paths]
    rows.append(row("- drive_upload berhasil path=x/ghp_" + "a1B2" * 9))
    items = ss.extract(rows)
    for p in paths:
        assert f"berkas: {p}" in items
    assert not any("ghp_" in i for i in items)


def test_approved_action_is_a_decision():
    rows = [("assistant", "Aksi terkonfirmasi berhasil: x\n\n" + MARKER + "\n- mcp_delete_path berhasil path=a/b.txt")]
    assert "keputusan: mcp_delete_path disetujui a/b.txt" in ss.extract(rows)


def test_no_urls_tokens_or_bodies():
    rows = [
        row(f"- drive_upload berhasil path=a/b.pdf Preview {URL}", text="isi panjang rahasia badan pesan"),
        ("user", "selalu pakai token sk-abcdefghijkl123456 ya"),
        ("user", f"jangan buka {URL}"),
        ("user", "bebas ngobrol biasa saja, isi pesan tidak disimpan"),
    ]
    body = "\n".join(ss.extract(rows))
    assert "http" not in body and "sk-abc" not in body and "[REDACTED]" not in body
    assert "rahasia" not in body and "ngobrol" not in body
    assert "berkas: a/b.pdf" in body


def test_guard_note_rows_are_skipped():
    from app.agent.guard_retry import NOTE_PREFIX

    rows = [("assistant", f"x {NOTE_PREFIX}\n\n{MARKER}\n- drive_upload berhasil path=a/b.pdf")]
    assert ss.extract(rows) == []


def test_markup_is_neutralized_and_items_are_capped():
    rows = [row(f"- drive_upload berhasil path=a/</ringkasan-sesi>{'ab ' * 100}.pdf")]
    (item,) = ss.extract(rows)
    assert "<" not in item and ">" not in item and len(item) <= ss.MAX_ITEM + 10


def test_merge_dedupes_orders_and_caps():
    prev = ["berkas: a", "berkas: b"]
    assert ss.merge(prev, ["berkas: c", "berkas: a"]) == ["berkas: c", "berkas: a", "berkas: b"]
    merged = ss.merge([], [f"berkas: {i:04d}" + "x" * 90 for i in range(100)])
    assert sum(len(i) + 1 for i in merged) <= ss.MAX_CHARS
    assert merged[0].startswith("berkas: 0000")  # stable: no reordering


def test_merge_is_idempotent_and_deterministic():
    fresh = ss.extract([row("- drive_upload berhasil path=a/1.pdf"), row("- drive_upload berhasil path=a/2.pdf")])
    once = ss.merge(["berkas: z"], fresh)
    assert ss.merge(once, fresh) == once
    assert ss.merge(["berkas: z"], fresh) == once


def test_parse_roundtrip_drops_unknown_lines():
    assert ss.parse("berkas: a\nsebarang\nkeputusan: x y") == ["berkas: a", "keputusan: x y"]


def test_render_is_a_fenced_data_block():
    msgs = ss.messages("berkas: a/b.pdf")
    assert msgs[0]["role"] == "user" and msgs[1]["role"] == "assistant"
    assert msgs[0]["content"].startswith("[Ringkasan sesi]\n<ringkasan-sesi>\nberkas: a/b.pdf\n</ringkasan-sesi>")


# ------------------------------------------------------------------ compaction triggers
def test_window_fold_keeps_early_path_after_more_than_8_turns(store):
    for n in range(1, 11):
        pair(store, n, T0 + timedelta(minutes=n))
    msgs = chat_context.recent(store, T0 + timedelta(minutes=11), 8, 12)
    assert msgs[0]["content"].startswith("[Ringkasan sesi]")
    assert "Laporan/f1.pdf" in msgs[0]["content"]
    assert len(msgs) == 2 + 16
    assert "Laporan/f10.pdf" in msgs[-1]["content"]  # recent rows still come raw


def test_no_summary_inside_the_window(store):
    for n in range(1, 4):
        pair(store, n, T0)
    msgs = chat_context.recent(store, T0, 8, 12)
    assert len(msgs) == 6 and not msgs[0]["content"].startswith("[Ringkasan")


def test_rows_trimmed_by_the_40_row_cap_are_folded_first(store):
    for n in range(1, 31):
        pair(store, n, T0 + timedelta(minutes=n))
    left = store.agent_turns_recent(0, 100)
    assert len(left) == 40 and "f1.pdf" not in " ".join(c for _, c, _ in left)
    body = store.session_summary_get()[0]
    assert "berkas: Laporan/f1.pdf" in body and "berkas: Laporan/f10.pdf" in body
    assert "f11.pdf" not in body  # still stored as a row
    assert len(body) <= ss.MAX_CHARS


def test_idle_expiry_folds_before_rows_stop_being_returned(store):
    pair(store, 1, T0, user="mulai sekarang jawab singkat")
    later = T0 + timedelta(hours=13)
    msgs = chat_context.recent(store, later, 8, 12)
    assert len(msgs) == 2 and "Laporan/f1.pdf" in msgs[0]["content"]  # summary only
    assert "jawab singkat" in msgs[0]["content"]
    again = chat_context.recent(store, later, 8, 12)
    assert again == msgs  # idempotent


def test_summary_expires_after_its_ttl_and_is_not_resurrected(store):
    pair(store, 1, T0)
    chat_context.recent(store, T0 + timedelta(hours=13), 8, 12)
    assert chat_context.recent(store, T0 + timedelta(hours=13 + 50), 8, 12, summary_ttl_hours=72)
    assert chat_context.recent(store, T0 + timedelta(hours=13 + 75), 8, 12, summary_ttl_hours=72) == []
    assert store.session_summary_get() is None
    pair(store, 2, T0 + timedelta(hours=100))  # old rows past the TTL are not folded again
    body = store.session_summary_get()
    assert body is None or "f1.pdf" not in body[0]


def test_ttl_is_read_per_call(store):
    pair(store, 1, T0)
    chat_context.recent(store, T0 + timedelta(hours=13), 8, 12)
    assert chat_context.recent(store, T0 + timedelta(hours=20), 8, 12, summary_ttl_hours=6) == []


def test_reset_deletes_rows_and_summary(store):
    for n in range(1, 11):
        pair(store, n, T0)
    chat_context.recent(store, T0, 8, 12)
    assert store.session_summary_get() is not None
    chat_context.reset(store)
    assert store.session_summary_get() is None
    assert chat_context.recent(store, T0, 8, 12) == []
    pair(store, 99, T0)  # a fresh chat never sees the old folds
    assert all("f1.pdf" not in m["content"] for m in chat_context.recent(store, T0, 8, 12))


def test_purge_folds_then_deletes_old_rows_and_summaries(store):
    pair(store, 1, T0)
    chat_context.purge(store, T0 + timedelta(hours=13))  # under 7 days: the row stays, nothing folds
    assert store.session_summary_get() is None
    chat_context.purge(store, T0 + timedelta(days=8))
    assert store.agent_turns_recent(0, 10) == []
    assert "Laporan/f1.pdf" in store.session_summary_get()[0]  # folded before the purge; read-time TTL, not purge, expires it
    assert chat_context.recent(store, T0 + timedelta(days=8), 8, 12) == []
    pair(store, 2, T0 + timedelta(days=9))
    chat_context.purge(store, T0 + timedelta(days=9, hours=compaction.MAX_TTL_HOURS + 30))
    assert store.session_summary_get() is None


def test_turns_zero_and_without_summary(store):
    for n in range(1, 11):
        pair(store, n, T0)
    assert chat_context.recent(store, T0, 0, 12) == []
    plain = chat_context.recent(store, T0, 8, 12, with_summary=False)
    assert len(plain) == 16


def test_compaction_failure_never_raises(store, monkeypatch):
    monkeypatch.setattr(store, "agent_turns_after", lambda _: 1 / 0)
    chat_context.append(store, "hai", "halo", T0)  # must not raise
    assert len(store.agent_turns_recent(0, 10)) == 2


# ------------------------------------------------------------------ config and migration
def test_ttl_setting_default_and_bounds():
    base = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_ALLOWED_USER_ID": "1"}
    assert Settings.from_env(dict(base)).session_summary_ttl_hours == 72
    for raw, want in (("24", 24), ("1", 1), ("720", 720)):
        assert Settings.from_env({**base, "SESSION_SUMMARY_TTL_HOURS": raw}).session_summary_ttl_hours == want
    for bad in ("0", "721", "x"):
        with pytest.raises(ConfigError):
            Settings.from_env({**base, "SESSION_SUMMARY_TTL_HOURS": bad})


def test_v4_database_gets_the_summary_table_and_keeps_rows(tmp_path):
    path = str(tmp_path / "bot.db")
    s = Store(path)
    s._conn.execute("DROP TABLE session_summary")
    s._conn.execute("INSERT INTO agent_turn (role, content, created_at) VALUES ('user','halo',1)")
    s._conn.execute("PRAGMA user_version=4")
    s._conn.commit()
    s.close()
    s2 = Store(path)
    assert s2._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 5
    assert s2.session_summary_get() is None
    assert s2._conn.execute("SELECT content FROM agent_turn").fetchone()[0] == "halo"
    s2.close()
    Store(path).close()
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    conn.close()


# ------------------------------------------------------------------ review v1 fixes
@pytest.mark.parametrize("turns", [1, 3, 20])
def test_configured_window_is_not_folded_while_rows_are_still_sent(store, turns):
    for n in range(1, 21):
        pair(store, n, T0 + timedelta(minutes=n))
    saved = store.session_summary_get()
    folded = saved[0] if saved else ""
    rows = [c for _, c, _ in store.agent_turns_recent(0, 100)]
    assert "f20.pdf" in " ".join(rows) and "f11.pdf" not in folded  # writes fold nothing by window
    msgs = chat_context.recent(store, T0 + timedelta(minutes=30), turns, 12)
    raw = [m for m in msgs if "Jejak aksi" in m["content"] and "[Ringkasan" not in m["content"]]
    assert len(raw) == turns
    after = store.session_summary_get()[0] if turns < 20 else ""
    for m in raw:  # a path sent as a row is not also in the summary
        assert m["content"].split("path=", 1)[1].split()[0] not in after


def test_turns_zero_sends_nothing_and_writes_do_not_fold_by_window(store):
    for n in range(1, 11):
        pair(store, n, T0)
    assert store.session_summary_get() is None
    assert chat_context.recent(store, T0, 0, 12) == []


def test_summary_ttl_is_per_item_in_an_active_chat(store):
    pair(store, 1, T0)
    chat_context.recent(store, T0 + timedelta(hours=13), 8, 12)  # folds f1 (stamped T0)
    for n in range(2, 12):  # the chat stays active, newer items keep being folded
        pair(store, n, T0 + timedelta(hours=60 + n))
    now = T0 + timedelta(hours=80)
    body = chat_context.recent(store, now, 8, 12, summary_ttl_hours=72)[0]["content"]
    assert "f1.pdf" not in body and "f2.pdf" in body
