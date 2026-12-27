from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.extract import ExtractionError, detect_kind, extract_full_text, read_slice, sha256_file
from tests.helpers import make_docx, make_pdf, write

MB = 1024 * 1024


def test_detect_kind(drive_root: Path) -> None:
    assert detect_kind(drive_root / "notes" / "kuliah.md") == "text"
    assert detect_kind(drive_root / "config.yaml") == "text"
    assert detect_kind(drive_root / "courses" / "makalah.pdf") == "pdf"
    assert detect_kind(drive_root / "courses" / "laporan.docx") == "docx"
    assert detect_kind(drive_root / "notes" / "foto.png") == "binary"


def test_utf8_slice_with_offset(tmp_path: Path) -> None:
    path = write(tmp_path, "a.md", "héllo wörld — ünïcode " * 10)
    kind, text, truncated = read_slice(path, 0, 5, MB)
    assert (kind, text, truncated) == ("text", "héllo", True)
    _, text, truncated = read_slice(path, 6, 5, MB)
    assert text == "wörld"
    full = path.read_text(encoding="utf-8")
    _, text, truncated = read_slice(path, 0, len(full), MB)
    assert text == full and truncated is False
    _, text, truncated = read_slice(path, len(full) + 10, 100, MB)
    assert text == "" and truncated is False


def test_large_text_slice_across_chunks(tmp_path: Path) -> None:
    content = "".join(f"line {i:06d}\n" for i in range(20000))  # ~240 KB, several chunks
    path = write(tmp_path, "big.txt", content)
    _, text, truncated = read_slice(path, 100_000, 50, MB)
    assert text == content[100_000:100_050]
    assert truncated is True


def test_json_and_code_are_text(tmp_path: Path) -> None:
    path = write(tmp_path, "data.json", '{"a": 1}')
    assert read_slice(path, 0, 100, MB)[1] == '{"a": 1}'
    path = write(tmp_path, "main.py", "print('hi')\n")
    assert read_slice(path, 0, 100, MB)[1] == "print('hi')\n"


def test_invalid_utf8_is_replaced(tmp_path: Path) -> None:
    path = write(tmp_path, "latin.txt", "caf\xe9".encode("latin-1"))
    assert read_slice(path, 0, 100, MB)[1] == "caf\ufffd"


def test_pdf_extraction(tmp_path: Path) -> None:
    path = write(tmp_path, "doc.pdf", make_pdf(["Hello PDF page one", "Second page text"]))
    kind, text, truncated = read_slice(path, 0, 10_000, MB)
    assert kind == "pdf"
    assert "Hello PDF page one" in text and "Second page text" in text
    assert text.index("Hello") < text.index("Second")
    assert truncated is False
    _, first, truncated = read_slice(path, 0, 5, MB)
    assert first == "Hello" and truncated is True


def test_docx_extraction_keeps_paragraphs_and_tables(tmp_path: Path) -> None:
    path = tmp_path / "doc.docx"
    make_docx(path, ["Paragraf pertama", "Paragraf kedua"], table=[["A", "B"], ["1", "2"]])
    kind, text, _ = read_slice(path, 0, 10_000, MB)
    assert kind == "docx"
    assert text == "Paragraf pertama\nParagraf kedua\nA | B\n1 | 2"


def test_binary_is_refused(drive_root: Path) -> None:
    with pytest.raises(ExtractionError, match="binary"):
        read_slice(drive_root / "notes" / "foto.png", 0, 100, MB)


def test_corrupt_pdf_raises_extraction_error(tmp_path: Path) -> None:
    path = write(tmp_path, "broken.pdf", b"this is not a pdf")
    with pytest.raises(ExtractionError):
        read_slice(path, 0, 100, MB)


def test_size_limit(tmp_path: Path) -> None:
    path = write(tmp_path, "doc.pdf", make_pdf(["x"]))
    with pytest.raises(ExtractionError, match="too large"):
        read_slice(path, 0, 100, max_bytes=10)
    text_path = write(tmp_path, "notes.md", "x" * 100)
    with pytest.raises(ExtractionError, match="too large"):
        extract_full_text(text_path, max_bytes=10)


def test_extract_full_text(drive_root: Path) -> None:
    text = extract_full_text(drive_root / "courses" / "laporan.docx", MB)
    assert "Laporan praktikum jaringan" in text and "Budi | A" in text


def test_sha256_file(tmp_path: Path) -> None:
    path = write(tmp_path, "a.txt", b"abc")
    assert sha256_file(path) == hashlib.sha256(b"abc").hexdigest()
