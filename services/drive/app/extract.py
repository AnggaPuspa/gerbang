"""Text extraction for read_file, search_files and auto-ingest.

Plain text and code are read as UTF-8, PDF goes through pypdf and DOCX through
python-docx. Both libraries are imported lazily so they only cost memory once a
PDF or DOCX is actually opened.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

SNIFF_BYTES = 8192
_TEXT_CHUNK = 64 * 1024
_HASH_CHUNK = 1024 * 1024


class ExtractionError(Exception):
    """The file cannot be turned into text."""


def detect_kind(path: Path) -> str:
    """Return 'pdf', 'docx', 'text' or 'binary'."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".docx":
        return "docx"
    try:
        with path.open("rb") as fh:
            head = fh.read(SNIFF_BYTES)
    except OSError as exc:
        raise ExtractionError(f"cannot open file: {exc.strerror or exc}") from exc
    return "binary" if b"\x00" in head else "text"


def _iter_text(path: Path) -> Iterator[str]:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        while chunk := fh.read(_TEXT_CHUNK):
            yield chunk


def _iter_pdf(path: Path) -> Iterator[str]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:  # noqa: BLE001 - any failure means we cannot read it
                unlocked = 0
            if not unlocked:
                raise ExtractionError("PDF is password-protected")
        for index, page in enumerate(reader.pages):
            text = page.extract_text() or ""
            yield ("\n\n" if index else "") + text
    except ExtractionError:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf raises many exception types
        raise ExtractionError(f"cannot read PDF: {exc}") from exc


def _iter_docx(path: Path) -> Iterator[str]:
    from docx import Document
    from docx.table import Table

    try:
        document = Document(str(path))
    except Exception as exc:  # noqa: BLE001 - python-docx raises many exception types
        raise ExtractionError(f"cannot read DOCX: {exc}") from exc
    first = True
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            text = "\n".join(
                " | ".join(cell.text.strip() for cell in row.cells) for row in block.rows
            )
        else:
            text = block.text
        if not text:
            continue
        yield text if first else "\n" + text
        first = False


def _check_size(path: Path, max_bytes: int) -> None:
    size = path.stat().st_size
    if size > max_bytes:
        raise ExtractionError(
            f"file is too large to extract ({size / 1048576:.1f} MB, limit {max_bytes / 1048576:.1f} MB)"
        )


def iter_text(path: Path, kind: str, max_bytes: int) -> Iterator[str]:
    """Yield the text of a file in pieces."""
    if kind == "text":
        yield from _iter_text(path)
        return
    if kind in ("pdf", "docx"):
        _check_size(path, max_bytes)
        yield from (_iter_pdf(path) if kind == "pdf" else _iter_docx(path))
        return
    raise ExtractionError("binary files are not supported (only text, code, JSON/YAML, PDF, DOCX)")


def read_slice(path: Path, offset: int, max_chars: int, max_bytes: int) -> tuple[str, str, bool]:
    """Return (kind, text, truncated) for characters [offset, offset + max_chars).

    Stops reading as soon as enough text is available, so a small slice of a large
    file stays cheap.
    """
    kind = detect_kind(path)
    parts: list[str] = []
    to_skip = offset
    needed = max_chars + 1  # one extra char tells us whether more text follows
    with closing(iter_text(path, kind, max_bytes)) as pieces:
        for piece in pieces:
            if to_skip:
                if len(piece) <= to_skip:
                    to_skip -= len(piece)
                    continue
                piece = piece[to_skip:]
                to_skip = 0
            parts.append(piece)
            needed -= len(piece)
            if needed <= 0:
                break
    text = "".join(parts)
    return kind, text[:max_chars], len(text) > max_chars


def extract_full_text(path: Path, max_bytes: int) -> str:
    """Full text of a document for ingest. Enforces the size limit for every kind."""
    _check_size(path, max_bytes)
    kind = detect_kind(path)
    return "".join(iter_text(path, kind, max_bytes)).replace("\x00", "")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
