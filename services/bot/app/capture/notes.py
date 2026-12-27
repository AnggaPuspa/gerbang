"""Pure note rendering for every capture kind. No I/O, no clock, no provider calls.

The vault path is ``notes/YYYY/<slug>.md`` where the slug is a deterministic,
timestamp-free name from the note content (see ``note_slug``). Frontmatter values from outside are passed
through ``one_line`` and ``json.dumps`` so they cannot break out of the block.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from app.capture.cleaning import one_line
from app.capture.writer import (
    CAPTURE_KINDS,
    KIND_FORWARD,
    KIND_LINK,
    KIND_PHOTO,
    KIND_TEXT,
    KIND_VOICE,
    build_frontmatter,
    note_slug_rel,
)
from app.naming import slugify

NOTES_DIR = "notes"
SUMMARY_MAX_CHARS = 600
_VALUE_MAX = 500
_URL_MAX = 2000


@dataclass(frozen=True, slots=True)
class NoteBody:
    """Everything a note may hold. Unused fields stay at their defaults."""

    text: str = ""  # the user's own text or caption, kept verbatim
    urls: tuple[str, ...] = ()
    title: str | None = None
    source_url: str | None = None
    fetch_status: str | None = None  # ok | partial | failed
    fail_reason: str | None = None
    meta_description: str | None = None
    summary: str | None = None
    excerpt: str | None = None
    cleaned: str | None = None  # voice
    raw_transcript: str | None = None  # voice
    transcript_status: str | None = None  # cleaned | raw
    duration_s: int | None = None
    description: str | None = None  # photo
    visible_text: str | None = None  # photo
    extraction_status: str | None = None  # ok | failed


_FALLBACK_SLUG = {
    KIND_TEXT: "catatan",
    KIND_FORWARD: "catatan",
    KIND_LINK: "tautan",
    KIND_VOICE: "catatan-suara",
    KIND_PHOTO: "catatan-foto",
}
_MD_NOISE = re.compile(r"^(?:---.*?---|#+\s*|[-*>]\s+)", re.MULTILINE | re.DOTALL)


def _domain(url: str) -> str:
    m = re.match(r"(?:https?://)?(?:www\.)?([^/\s?#:]+)", url or "", re.IGNORECASE)
    return m.group(1).replace(".", " ") if m else ""


def note_slug(kind: str, body: NoteBody, title_hint: str | None = None) -> str:
    """Deterministic slug for a note. Never empty, never a timestamp or id."""
    if title_hint:
        s = slugify(title_hint, drop_stopwords=False)
        if s:
            return s
    if kind in (KIND_TEXT, KIND_FORWARD):
        sources = [body.text]
    elif kind == KIND_LINK:
        url = (body.urls[0] if body.urls else None) or body.source_url or ""
        sources = [body.title or "", body.text, _domain(url)]
    elif kind == KIND_VOICE:
        sources = [body.cleaned or "", body.raw_transcript or ""]
    elif kind == KIND_PHOTO:
        sources = [body.description or "", body.text, body.visible_text or ""]
    else:
        sources = []
    for src in sources:
        s = slugify(_MD_NOISE.sub(" ", src or ""))
        if s:
            return s
    return _FALLBACK_SLUG.get(kind, "catatan")


def note_rel(captured_at: datetime, slug: str) -> str:
    """Path under the notes root: ``YYYY/<slug>.md``."""
    return note_slug_rel(captured_at, slug)


def note_vault_rel(rel: str) -> str:
    """Path as shown to the user: ``notes/YYYY/<slug>.md``."""
    return f"{NOTES_DIR}/{rel}"


def _q(value: str, max_chars: int = _VALUE_MAX) -> str:
    return json.dumps(one_line(value, max_chars), ensure_ascii=False)


def _extra_fields(kind: str, b: NoteBody) -> list[str]:
    lines: list[str] = []
    if kind == KIND_LINK:
        if b.source_url:
            lines.append(f"source_url: {_q(b.source_url, _URL_MAX)}")
        if b.title:
            lines.append(f"title: {_q(b.title)}")
        if b.fetch_status:
            lines.append(f"fetch_status: {_q(b.fetch_status, 20)}")
    elif kind == KIND_VOICE:
        if b.duration_s is not None:
            lines.append(f"duration_s: {max(0, int(b.duration_s))}")
        if b.transcript_status:
            lines.append(f"transcript_status: {_q(b.transcript_status, 20)}")
    elif kind == KIND_PHOTO:
        if b.extraction_status:
            lines.append(f"extraction_status: {_q(b.extraction_status, 20)}")
    return lines


def _section(title: str, content: str | None) -> str:
    return f"## {title}\n{content}" if content else ""


def _join(parts: list[str]) -> str:
    return "\n\n".join(p for p in parts if p)


def _body(kind: str, b: NoteBody) -> str:
    if kind in (KIND_TEXT, KIND_FORWARD):
        return b.text
    if kind == KIND_VOICE:
        raw = b.raw_transcript or ""
        cleaned = b.cleaned if b.cleaned else raw
        return _join([_section("Catatan", cleaned), _section("Transkrip mentah", raw)])
    if kind == KIND_LINK:
        urls = list(b.urls) or ([b.source_url] if b.source_url else [])
        parts = [b.text]
        if urls:
            parts.append("## Tautan\n" + "\n".join(f"- {u}" for u in urls))
        status = b.fetch_status
        if status == "failed":
            if b.fail_reason:
                parts.append(_section("Catatan pengambilan", b.fail_reason))
        elif status == "partial":
            parts.append(_section("Deskripsi (meta)", b.meta_description))
        else:
            if b.summary:
                parts.append(
                    _section("Ringkasan", one_line(b.summary, SUMMARY_MAX_CHARS))
                )
            parts.append(_section("Cuplikan", b.excerpt))
        return _join(parts)
    if kind == KIND_PHOTO:
        return _join(
            [
                _section("Keterangan", b.text),
                _section("Deskripsi", b.description),
                _section("Teks di gambar", b.visible_text),
            ]
        )
    raise ValueError(f"unknown kind: {kind!r}")


def render_note(
    kind: str, message_id: int, captured_at: datetime, body: NoteBody
) -> str:
    """Frontmatter, a blank line, the kind's body, a trailing newline."""
    if kind not in CAPTURE_KINDS:
        raise ValueError(f"unknown kind: {kind!r}")
    head = build_frontmatter(message_id, captured_at, kind)
    extras = _extra_fields(kind, body)
    if extras:
        head = head[: -len("---\n")] + "\n".join(extras) + "\n---\n"
    return f"{head}\n{_body(kind, body)}\n"
