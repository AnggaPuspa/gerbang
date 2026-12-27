"""Bounded text snippets from documents, so the agent can understand and name them.

Everything returned is untrusted data. Any failure gives an empty string. Nothing
here logs content, names or sizes.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

log = logging.getLogger(__name__)

TEXT_PREFIX_BYTES = 64 * 1024
DOCX_MAX_MEMBER_BYTES = 2 * 1024 * 1024
DOCX_MAX_MEMBERS = 200
PDF_TIMEOUT_SECONDS = 15.0
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_WS_RE = re.compile(r"[ \t\u00a0]+")
_BLANKS_RE = re.compile(r"\n{3,}")

KIND_PDF = "pdf"
KIND_DOCX = "docx"
KIND_TEXT = "text"


def kind_of(name: str, mime: str | None) -> str | None:
    """'pdf', 'docx', 'text' or None for a document we cannot read."""
    n = (name or "").lower()
    m = (mime or "").lower()
    if n.endswith(".pdf") or m == "application/pdf":
        return KIND_PDF
    if n.endswith(".docx") or m.endswith("wordprocessingml.document"):
        return KIND_DOCX
    if n.endswith((".txt", ".md", ".csv")) or m in ("text/plain", "text/markdown", "text/csv"):
        return KIND_TEXT
    return None


def prefix_limit(kind: str | None, pdf_max_mb: int) -> int:
    """How many bytes of the file to fetch for a snippet."""
    if kind in (KIND_PDF, KIND_DOCX):
        return pdf_max_mb * 1024 * 1024
    return TEXT_PREFIX_BYTES


def clean_text(text: str, max_chars: int) -> str:
    out = "".join(
        ch if ch in "\n\t" or unicodedata.category(ch)[0] != "C" else " " for ch in text
    )
    out = _WS_RE.sub(" ", out)
    out = "\n".join(line.strip() for line in out.splitlines())
    out = _BLANKS_RE.sub("\n\n", out).strip()
    return out[:max_chars]


def _text_snippet(data: bytes, max_chars: int) -> str:
    return clean_text(data[:TEXT_PREFIX_BYTES].decode("utf-8", errors="replace"), max_chars)


def _docx_snippet(data: bytes, max_chars: int) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if len(infos) > DOCX_MAX_MEMBERS:
            return ""
        try:
            info = zf.getinfo("word/document.xml")
        except KeyError:
            return ""
        if info.file_size > DOCX_MAX_MEMBER_BYTES:
            return ""
        with zf.open(info) as fh:
            raw = fh.read(DOCX_MAX_MEMBER_BYTES + 1)
    if len(raw) > DOCX_MAX_MEMBER_BYTES or b"<!ENTITY" in raw or b"<!DOCTYPE" in raw:
        return ""
    root = ET.fromstring(raw)
    paragraphs: list[str] = []
    total = 0
    for p in root.iter(f"{_W_NS}p"):
        text = "".join(t.text or "" for t in p.iter(f"{_W_NS}t"))
        if text.strip():
            paragraphs.append(text)
            total += len(text)
            if total >= max_chars * 2:
                break
    return clean_text("\n".join(paragraphs), max_chars)


def _pdf_snippet(data: bytes, max_chars: int, pages: int) -> str:
    from pypdf import PdfReader  # lazy: only needed for PDFs

    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        return ""
    parts: list[str] = []
    total = 0
    for i, page in enumerate(reader.pages):
        if i >= pages:
            break
        parts.append(page.extract_text() or "")
        total += len(parts[-1])
        if total >= max_chars:
            break
    return clean_text("\n".join(parts), max_chars)


def _extract_sync(kind: str, data: bytes, max_chars: int, pages: int) -> str:
    if kind == KIND_TEXT:
        return _text_snippet(data, max_chars)
    if kind == KIND_DOCX:
        return _docx_snippet(data, max_chars)
    if kind == KIND_PDF:
        return _pdf_snippet(data, max_chars, pages)
    return ""


async def extract_snippet(
    name: str,
    mime: str | None,
    data: bytes,
    *,
    max_chars: int = 1500,
    pdf_pages: int = 3,
    pdf_max_bytes: int = 6 * 1024 * 1024,
) -> str:
    """Return a cleaned text snippet, or '' when unreadable. Never raises."""
    try:
        kind = kind_of(name, mime)
        if kind is None or not data:
            return ""
        if kind in (KIND_PDF, KIND_DOCX) and len(data) > pdf_max_bytes:
            return ""
        return await asyncio.wait_for(
            asyncio.to_thread(_extract_sync, kind, bytes(data), max_chars, pdf_pages),
            PDF_TIMEOUT_SECONDS,
        )
    except asyncio.CancelledError:
        raise
    except BaseException as exc:  # noqa: BLE001 - malformed input is routine
        log.info("snippet failed: %s", type(exc).__name__)
        return ""
