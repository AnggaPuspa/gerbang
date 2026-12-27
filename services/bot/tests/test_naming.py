"""Pure naming rules (app/naming.py)."""
from __future__ import annotations

import re

import pytest

from app.naming import build_upload_filename, is_generic_filename, slugify

_BAD = re.compile(r"tg\d|\d{4}-\d{2}-\d{2}|\d{2}[:.]\d{2}")


def test_slugify_basic_and_diacritics():
    assert slugify("Ide fitur preview file Telegram") == "ide-fitur-preview-file-telegram"
    assert slugify("Café Résumé Ünïcode") == "cafe-resume-unicode"


def test_slugify_drops_stopwords_for_text():
    assert slugify("Daftar belanja untuk kabel HDMI") == "daftar-belanja-kabel-hdmi"
    assert slugify("yang dan di", drop_stopwords=True) == "yang-dan-di"  # never empties


def test_slugify_limits_words_and_length():
    s = slugify("satu dua tiga empat lima enam tujuh delapan sembilan")
    assert s.count("-") == 6
    assert len(slugify("a" * 200)) <= 60
    assert len(slugify(" ".join(["kata" * 5] * 7))) <= 60


def test_slugify_strips_control_url_and_symbols():
    assert slugify("halo\x00\x07 dunia\n\t!!") == "halo-dunia"
    assert slugify("lihat https://x.com/a?b=1 sekarang") == "lihat-sekarang"
    assert slugify("../../etc/passwd") == "etc-passwd"
    assert slugify("???") == ""


def test_slugify_removes_timestamps_and_tg_ids_but_keeps_year():
    for raw in ("rapat 2026-01-02 1030 tg181", "tg181 rapat 10:30", "rapat 2026-01-02"):
        assert slugify(raw) == "rapat"
    assert slugify("rencana 2026 kuliah") == "rencana-2026-kuliah"


@pytest.mark.parametrize(
    "name",
    [
        "img_001.jpg", "IMG-20240101-WA0001.jpg", "Document (1).pdf", "scan.pdf",
        "file_123.pdf", "photo_2024-01-01_10-00-00.jpg", "WhatsApp Image 2024-01-01 at 10.00.jpg",
        "Screenshot 2024-01-01.png", "untitled.docx", "123456.pdf", "deadbeef1234.jpg", "",
    ],
)
def test_generic_names(name):
    assert is_generic_filename(name)


@pytest.mark.parametrize("name", ["laporan-praktikum.pdf", "Ringkasan Statistika.docx", "krs-2026.pdf"])
def test_meaningful_names(name):
    assert not is_generic_filename(name)


def test_build_upload_filename_priority():
    assert build_upload_filename(user_filename="Laporan Akhir.pdf", title="x", original_name="a.pdf") == "laporan-akhir.pdf"
    assert build_upload_filename(original_name="Jadwal Kuliah.pdf", title="lain") == "jadwal-kuliah.pdf"
    assert build_upload_filename(original_name="IMG_001.jpg", title="Papan tulis statistika") == "papan-tulis-statistika.jpg"
    assert build_upload_filename(original_name="IMG_001.jpg", fallback_text="catatan rapat bem hari ini") == "catatan-rapat-bem-hari.jpg"
    assert build_upload_filename(original_name="IMG_001.jpg", kind="photo") == "foto.jpg"
    assert build_upload_filename(original_name="scan.pdf", mime_or_ext="application/pdf") == "dokumen.pdf"


def test_build_upload_filename_extension_and_no_timestamp():
    assert build_upload_filename(title="Slide", mime_or_ext="image/jpeg", kind="photo") == "slide.jpg"
    assert build_upload_filename(title="Slide", mime_or_ext=".exe") == "slide"
    out = build_upload_filename(title="rapat 2026-01-02 10:30 tg181", mime_or_ext=".pdf")
    assert out == "rapat.pdf" and not _BAD.search(out)
