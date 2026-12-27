import io
import zipfile

import pypdf

from app.uploads.snippets import extract_snippet, kind_of
from tests.upload_helpers import arun, make_docx, make_pdf


@arun
async def test_pdf_first_pages_only():
    data = make_pdf("Pedoman Tugas Akhir", pages=5)
    s = await extract_snippet("a.pdf", "application/pdf", data, pdf_pages=2)
    assert "Pedoman Tugas Akhir 1" in s and "Pedoman Tugas Akhir 2" in s
    assert "Akhir 3" not in s


@arun
async def test_pdf_char_cap_and_control_chars():
    data = make_pdf("Kata " * 200, pages=1)
    s = await extract_snippet("a.pdf", None, data, max_chars=200)
    assert 0 < len(s) <= 200


@arun
async def test_malformed_pdf_returns_empty():
    assert await extract_snippet("a.pdf", None, b"%PDF-1.4 garbage") == ""
    assert await extract_snippet("a.pdf", None, b"") == ""


@arun
async def test_oversized_pdf_skipped():
    data = make_pdf("Halo")
    assert await extract_snippet("a.pdf", None, data, pdf_max_bytes=100) == ""


@arun
async def test_encrypted_pdf_returns_empty():
    w = pypdf.PdfWriter()
    w.add_blank_page(100, 100)
    w.encrypt("pw")
    buf = io.BytesIO()
    w.write(buf)
    assert await extract_snippet("a.pdf", None, buf.getvalue()) == ""


@arun
async def test_text_truncated_and_cleaned():
    data = ("baris \x00 satu\n" + "x" * 200_000).encode()
    s = await extract_snippet("n.md", "text/markdown", data, max_chars=300)
    assert len(s) <= 300 and "\x00" not in s and s.startswith("baris")


@arun
async def test_text_invalid_utf8_replaced():
    s = await extract_snippet("n.txt", None, b"abc \xff\xfe def")
    assert s.startswith("abc") and "def" in s


@arun
async def test_docx_paragraphs():
    s = await extract_snippet("a.docx", None, make_docx(["Laporan UAS", "Big Data"]))
    assert "Laporan UAS" in s and "Big Data" in s


@arun
async def test_docx_malformed_and_zipbomb():
    assert await extract_snippet("a.docx", None, b"not a zip") == ""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<a>" + "A" * (3 * 1024 * 1024) + "</a>")
    assert await extract_snippet("a.docx", None, buf.getvalue()) == ""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(300):
            zf.writestr(f"f{i}.txt", "x")
        zf.writestr("word/document.xml", "<a/>")
    assert await extract_snippet("a.docx", None, buf.getvalue()) == ""


@arun
async def test_docx_entity_rejected():
    xml = '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "boom">]><a>&x;</a>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml)
    assert await extract_snippet("a.docx", None, buf.getvalue()) == ""


def test_kind_of():
    assert kind_of("x.PDF", None) == "pdf" and kind_of("x", "text/plain") == "text"
    assert kind_of("x.zip", "application/zip") is None
