"""Text from in-memory PDF, DOCX and plain-text bytes (no temp files, no disk writes).

The path-based helpers in ``app.extract`` stay untouched. pypdf and python-docx accept file
objects, so ``io.BytesIO`` is enough. Reading stops once ``max_chars`` are collected.
"""
from __future__ import annotations

import io

from app.extract import ExtractionError

MAX_PDF_PAGES = 60
TEXT_SUFFIXES = (".txt", ".md")
SNIFF = 8192


def kind_of(name: str) -> str | None:
    """'pdf', 'docx', 'text' or None (not readable as text)."""
    lower = (name or "").lower()
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".docx"):
        return "docx"
    if lower.endswith(TEXT_SUFFIXES):
        return "text"
    return None


def _pdf(data: bytes, max_chars: int) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractionError("PDF is password-protected")
        parts: list[str] = []
        total = 0
        for page in reader.pages[:MAX_PDF_PAGES]:
            text = page.extract_text() or ""
            parts.append(text)
            total += len(text)
            if total >= max_chars:
                break
        return "\n\n".join(parts)
    except ExtractionError:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf raises many exception types
        raise ExtractionError("cannot read PDF") from exc


def _docx(data: bytes, max_chars: int) -> str:
    from docx import Document
    from docx.table import Table

    try:
        document = Document(io.BytesIO(data))
        parts: list[str] = []
        total = 0
        for block in document.iter_inner_content():
            if isinstance(block, Table):
                text = "\n".join(
                    " | ".join(cell.text.strip() for cell in row.cells) for row in block.rows
                )
            else:
                text = block.text
            if text:
                parts.append(text)
                total += len(text)
            if total >= max_chars:
                break
        return "\n".join(parts)
    except Exception as exc:  # noqa: BLE001 - python-docx raises many exception types
        raise ExtractionError("cannot read DOCX") from exc


def extract_bytes(data: bytes, name: str, max_chars: int) -> str:
    """Plain text of the file (may be longer than ``max_chars``; callers cap it)."""
    kind = kind_of(name)
    if kind is None:
        raise ExtractionError("unsupported file type")
    if kind == "pdf":
        text = _pdf(data, max_chars)
    elif kind == "docx":
        text = _docx(data, max_chars)
    else:
        if b"\x00" in data[:SNIFF]:
            raise ExtractionError("binary file")
        text = data.decode("utf-8", errors="replace")
    return text.replace("\x00", "")
