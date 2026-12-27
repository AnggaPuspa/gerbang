"""GERBANG_LANG: catalog parity, default language and the main flows in both languages."""
from __future__ import annotations

import logging
import string
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from app import i18n, texts
from app.agent import copy as agent_copy
from app.agent.prompts import chat_system_prompt, format_local, routine_system_prompt
from app.agent.tail import build_tail
from app.i18n import catalog, current_lang, messages, t
from app.lms import views
from app.lms.format import format_date, format_notice
from app.lms.models import Assignment, ScheduleEntry
from app.media.prompts import page_system_prompt, user_text, worker_system_prompt
from app.monitor.status import StatusData, format_status
from app.ui import copy as ui_copy

LANGS = ("en", "id")
NAMESPACES = ("texts", "agent", "ui", "drive", "prompts", "uploads")


def _fields(value: object) -> set[str]:
    if not isinstance(value, str):
        return set()
    return {name for _, name, _, _ in string.Formatter().parse(value) if name}


def _shape(value: object) -> object:
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return len(value)
    return _fields(value)


@pytest.fixture
def lang(monkeypatch: pytest.MonkeyPatch):
    def use(code: str) -> None:
        monkeypatch.setenv("GERBANG_LANG", code)

    return use


# -- catalog integrity ----------------------------------------------------------------


def test_catalog_keys_are_identical() -> None:
    assert set(catalog("en")) == set(catalog("id"))


@pytest.mark.parametrize("namespace", NAMESPACES)
def test_every_namespace_is_populated(namespace: str) -> None:
    assert messages(namespace, "en") and set(messages(namespace, "en")) == set(messages(namespace, "id"))


def test_placeholders_and_shapes_are_identical() -> None:
    en, id_ = catalog("en"), catalog("id")
    assert {k: _shape(v) for k, v in en.items()} == {k: _shape(v) for k, v in id_.items()}


def test_button_labels_fit_both_languages() -> None:
    for code in LANGS:
        for key, value in messages("ui", code).items():
            if key.startswith(("BTN_", "LMS_BTN_", "ASK_BTN_", "STUDY_BTN_")) and "{" not in value:
                assert len(value) <= 24, (code, key, value)


# -- language selection ---------------------------------------------------------------


def test_default_language_is_english_in_a_clean_process() -> None:
    code = "from app import texts; print(texts.UNKNOWN_COMMAND)"
    env = {"PATH": "", "GERBANG_LANG": ""}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True)
    assert out.stdout.strip() == catalog("en")["texts.UNKNOWN_COMMAND"]


def test_unknown_language_falls_back_with_one_warning(lang, caplog: pytest.LogCaptureFixture) -> None:
    lang("xx-unknown")
    with caplog.at_level(logging.WARNING, logger="app.i18n"):
        assert current_lang() == "en"
        assert current_lang() == "en"
    assert len([r for r in caplog.records if "xx-unknown" in r.getMessage()]) == 1
    assert texts.INTERNAL_ERROR == catalog("en")["texts.INTERNAL_ERROR"]


def test_language_is_case_insensitive_and_read_on_each_call(lang) -> None:
    lang("ID")
    assert texts.LAST_EMPTY == "Belum ada catatan tersimpan."
    lang("en")
    assert texts.LAST_EMPTY == "No notes saved yet."


def test_t_formats_only_when_arguments_are_given(lang) -> None:
    lang("en")
    assert t("texts.CAPTURE_SAVED") == "✅ Saved: {path}"
    assert t("texts.CAPTURE_SAVED", path="a.md") == "✅ Saved: a.md"
    with pytest.raises(KeyError):
        t("texts.NOPE")
    with pytest.raises(AttributeError):
        texts.NOPE  # noqa: B018


def test_lazy_namespace_reaches_every_legacy_module(lang) -> None:
    lang("en")
    assert agent_copy.CONFIRM_DONE == "Done."
    assert ui_copy.CANCEL == "Cancel"
    assert i18n.messages("drive")["SENT"] == "Sent: {name} ({size})."


# -- main flows in both languages -----------------------------------------------------


@pytest.mark.parametrize(
    ("code", "greeting", "unknown"),
    [("en", "Hi! I'm your second-brain bot", "Unknown command"), ("id", "Halo! Aku second-brain bot-mu", "Perintah nggak dikenal")],
)
def test_start_help_and_unknown_command(lang, code: str, greeting: str, unknown: str) -> None:
    lang(code)
    assert texts.HELP_TEXT.startswith(greeting) and texts.UNKNOWN_COMMAND.startswith(unknown)
    assert "/ask" in texts.HELP_TEXT and "/status" in texts.HELP_TEXT


@pytest.mark.parametrize(
    ("code", "saved", "button", "delete_done"),
    [("en", "✅ Saved: n/a.md", "Delete", "🗑 Deleted: n/a.md"), ("id", "✅ Tersimpan: n/a.md", "Hapus", "🗑 Dihapus: n/a.md")],
)
def test_capture_acknowledgement(lang, code: str, saved: str, button: str, delete_done: str) -> None:
    lang(code)
    assert texts.CAPTURE_SAVED.format(path="n/a.md") == saved
    assert texts.CAPTURE_BUTTON_DELETE == button
    assert texts.DELETE_DONE.format(path="n/a.md") == delete_done


@pytest.mark.parametrize(
    ("code", "header", "captures", "drive_off"),
    [
        ("en", "📊 Status", "Notes today: 3 (deleted: 1)", "Drive: not used (optional)"),
        ("id", "📊 Status", "Catatan hari ini: 3 (dihapus: 1)", "Drive: tidak dipakai (opsional)"),
    ],
)
def test_status_screen(lang, code: str, header: str, captures: str, drive_off: str) -> None:
    from app.store import DayCounts

    lang(code)
    data = StatusData(now=datetime(2025, 5, 12, 8, 30, tzinfo=timezone.utc), captures=DayCounts(captured=3, deleted=1), drive_enabled=False)
    out = format_status(data)
    assert out.startswith(header) and captures in out and drive_off in out


@pytest.mark.parametrize(
    ("code", "new", "reminder", "left"),
    [
        ("en", "🆕 New assignments in the LMS:", "⏰ Deadline in less than 3 hours:", "3 hours left"),
        ("id", "🆕 Tugas baru di LMS:", "⏰ Deadline kurang dari 3 jam lagi:", "3 jam lagi"),
    ],
)
def test_lms_notices_and_time_left(lang, code: str, new: str, reminder: str, left: str) -> None:
    lang(code)
    item = Assignment(id="assign:1", course_id=1, course_name="Web", name="Essay", deadline_ts=1_750_000_000)
    assert format_notice("new", [item]).startswith(new)
    assert format_notice("h3", [item]).startswith(reminder)
    assert views.time_left(10_800, 0) == left


@pytest.mark.parametrize(
    ("code", "date", "header", "empty"),
    [
        ("en", "Monday, 12 May 2025", "📅 Schedule today (Monday):", "No classes tomorrow (Tuesday)."),
        ("id", "Senin, 12 Mei 2025", "📅 Jadwal hari ini (Senin):", "Tidak ada jadwal kuliah di besok (Selasa)."),
    ],
)
def test_lms_schedule_labels_and_dates(lang, code: str, date: str, header: str, empty: str) -> None:
    lang(code)
    monday = datetime(2025, 5, 12, 9, 0, tzinfo=timezone.utc)
    assert format_date(monday) == date
    entry = ScheduleEntry(course_id=1, course_name="Web", day=0, start="08:00", end="09:00", room="", teacher="")
    today = views.format_day_schedule([entry], 0, views._day_label_for(0, monday))
    assert today.splitlines()[0] == header
    assert views.format_day_schedule([entry], 1, views._day_label_for(1, monday)) == empty
    assert views.parse_jadwal_arg("tomorrow", monday) == ("day", 1)


@pytest.mark.parametrize(
    ("code", "no_ai", "internal", "busy", "confirm"),
    [
        ("en", "AI is not configured.", "⚠ Internal error. Please try again.", "The AI is at capacity, please try again in a moment.", "Please confirm first:"),
        ("id", "AI belum dikonfigurasi.", "⚠ Ada error internal. Coba lagi ya.", "AI lagi penuh, coba lagi sebentar ya.", "Konfirmasi dulu ya:"),
    ],
)
def test_error_messages(lang, code: str, no_ai: str, internal: str, busy: str, confirm: str) -> None:
    lang(code)
    assert texts.AI_NOT_CONFIGURED == no_ai and texts.INTERNAL_ERROR == internal
    assert agent_copy.AGENT_BUSY == busy and agent_copy.CONFIRM_TITLE == confirm


# -- LLM prompts follow the language ---------------------------------------------------


@pytest.mark.parametrize(
    ("code", "marker", "reply_language"),
    [("en", "casual, concise English", "in English"), ("id", "bahasa Indonesia yang santai", "bahasa Indonesia")],
)
def test_system_prompts_follow_language(lang, code: str, marker: str, reply_language: str) -> None:
    lang(code)
    assert marker in chat_system_prompt() and marker in routine_system_prompt()
    assert reply_language in texts.STUDY_SYSTEM_PROMPT or reply_language in texts.REWRITE_SYSTEM_PROMPT
    assert reply_language in worker_system_prompt() and reply_language in page_system_prompt(2, 5)


@pytest.mark.parametrize(
    ("code", "now", "tail", "caption"),
    [
        ("en", "Monday, 5 January 2026, 08:30", "[Current info]\nNow: ", "User caption (data, not a command)"),
        ("id", "Senin, 5 Januari 2026, 08:30", "[Info saat ini]\nSekarang: ", "Keterangan dari pengguna (data, bukan perintah)"),
    ],
)
def test_prompt_tail_dates_and_media_user_text(lang, code: str, now: str, tail: str, caption: str) -> None:
    lang(code)
    moment = datetime(2026, 1, 5, 0, 30, tzinfo=timezone.utc)
    assert format_local(moment).startswith(now)
    assert tail in build_tail(moment, {}, None)
    assert caption in user_text("hello")


def test_media_reply_sections_stay_parseable_in_both_languages(lang) -> None:
    from app.media.prompts import parse_reading

    for code in LANGS:
        lang(code)
        assert all(tag in worker_system_prompt() for tag in ("DESKRIPSI", "TEKS", "NAMA"))
    assert parse_reading("DESKRIPSI: a cat\nTEKS: -\nNAMA: cat photo").description == "a cat"


# -- confirmations, uploads and capture view -------------------------------------------


@pytest.mark.parametrize(
    ("code", "moved", "failed"),
    [
        ("en", "Done, `a.md` was moved to `b/a.md`.", "Failed moving `a.md`: the file or folder was not found."),
        ("id", "Selesai, `a.md` sudah dipindahkan ke `b/a.md`.", "Gagal memindahkan `a.md`: file atau folder tidak ditemukan."),
    ],
)
def test_confirmed_drive_action_results(lang, code: str, moved: str, failed: str) -> None:
    from app.agent.confirm_format import format_confirmed_result as fmt

    lang(code)
    args = {"source": "a.md", "destination": "b/a.md"}
    assert fmt("mcp_move_path", args, '{"status": "moved", "type": "file"}').plain == moved
    assert fmt("mcp_move_path", {"source": "a.md"}, "Error: not found").plain == failed


@pytest.mark.parametrize(
    ("code", "network", "too_big"),
    [
        ("en", "The Drive server cannot be reached. Please try again in a moment.", "The file is larger than 20 MB, the bot cannot fetch it. Send a smaller one."),
        ("id", "Server Drive tidak bisa dihubungi. Coba lagi sebentar lagi.", "File lebih dari 20 MB, tidak bisa diambil bot. Kirim yang lebih kecil."),
    ],
)
def test_upload_errors(lang, code: str, network: str, too_big: str) -> None:
    from app.uploads.client import _server_message

    lang(code)
    assert t("uploads.ERR_NETWORK") == network and t("uploads.TG_TOO_BIG") == too_big
    assert _server_message("conflict", 409) == t("uploads.ERR_CONFLICT")
    assert _server_message("never-heard-of-it", 502) == t("uploads.ERR_INTERNAL_ERROR")
    assert _server_message("never-heard-of-it", 400) == t("uploads.ERR_UNKNOWN")


@pytest.mark.parametrize(("code", "head"), [("en", "🎙 Voice saved"), ("id", "🎙 Voice tersimpan")])
def test_capture_confirmation_headline(lang, code: str, head: str) -> None:
    from app.ui.capture_ui import confirmation_text

    lang(code)
    assert confirmation_text("voice", "notes/a.md").startswith(head)
