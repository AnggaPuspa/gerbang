"""Pure helpers for Quick Capture: filename, classification and frontmatter.

Only ``atomic_write`` touches the filesystem; everything else is pure.
"""

from __future__ import annotations

import os
import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator
from zoneinfo import ZoneInfo

from app.security import open_nofollow, safe_path

WITA = ZoneInfo("Asia/Makassar")

KIND_FORWARD = "forward"
KIND_LINK = "link"
KIND_TEXT = "text"
KIND_VOICE = "voice"
KIND_PHOTO = "photo"
CAPTURE_KINDS = (KIND_TEXT, KIND_LINK, KIND_FORWARD, KIND_VOICE, KIND_PHOTO)

# Front matter ``source`` value: telegram unless a caller (the agent) overrides it
# for the current task only, so concurrent captures never see each other's value.
DEFAULT_SOURCE = "telegram"
_SOURCE: ContextVar[str] = ContextVar("capture_source", default=DEFAULT_SOURCE)


@contextmanager
def source_override(source: str) -> Iterator[None]:
    token = _SOURCE.set(source)
    try:
        yield
    finally:
        _SOURCE.reset(token)


_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_URL_ENTITY_TYPES = frozenset({"url", "text_link"})


def to_wita(dt: datetime) -> datetime:
    """Convert a datetime to WITA. Naive datetimes are assumed to be UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(WITA)


def build_rel_path(dt: datetime, message_id: int) -> str:
    """Return ``YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md`` (relative to notes)."""
    local = to_wita(dt)
    mid = int(message_id)
    return f"{local:%Y}/{local:%Y-%m-%d-%H%M}-tg{mid}.md"


def note_slug_rel(dt: datetime, slug: str) -> str:
    """Return ``YYYY/<slug>.md`` (year folder from the WITA year of ``dt``)."""
    return f"{to_wita(dt):%Y}/{slug}.md"


def format_captured_at(dt: datetime) -> str:
    """ISO-8601 timestamp in WITA with a ``+08:00`` offset."""
    return to_wita(dt).isoformat(timespec="seconds")


def classify(
    text: str,
    *,
    is_forward: bool = False,
    entity_types: Iterable[str] = (),
) -> str:
    """Classify with precedence forward > link > text."""
    if is_forward:
        return KIND_FORWARD
    if any(t in _URL_ENTITY_TYPES for t in entity_types) or _URL_RE.search(text or ""):
        return KIND_LINK
    return KIND_TEXT


def classify_message(message: Any) -> str:
    """Classify a python-telegram-bot ``Message`` (duck-typed)."""
    text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    is_forward = (
        getattr(message, "forward_origin", None) is not None
        or getattr(message, "forward_date", None) is not None
    )
    entities = list(getattr(message, "entities", None) or []) + list(
        getattr(message, "caption_entities", None) or []
    )
    return classify(
        text,
        is_forward=is_forward,
        entity_types=[str(getattr(e, "type", "")) for e in entities],
    )


def build_frontmatter(message_id: int, dt: datetime, kind: str) -> str:
    """Build the YAML frontmatter block, ending with a closing ``---`` line."""
    if kind not in CAPTURE_KINDS:
        raise ValueError(f"unknown kind: {kind!r}")
    return (
        "---\n"
        f"source: {_SOURCE.get()}\n"
        f"tg_message_id: {int(message_id)}\n"
        f"captured_at: {format_captured_at(dt)}\n"
        f"kind: {kind}\n"
        "tags: [telegram, capture]\n"
        "---\n"
    )


def atomic_write(root: str | os.PathLike[str], rel: str, content: str) -> str:
    """Atomically write ``content`` to ``rel`` under ``root``; return the final path.

    Creates the parent (year) folder with safe-path checks, writes a hidden
    temp file in the same directory (``O_CREAT|O_EXCL|O_WRONLY|O_NOFOLLOW``),
    fsyncs it, then ``os.replace``s it onto the final name. The temp file is
    removed on any error.
    """
    final = safe_path(root, rel)
    directory, name = os.path.split(final)
    year_rel = os.path.dirname(rel)
    if year_rel:
        year_dir = safe_path(root, year_rel)
        os.makedirs(year_dir, exist_ok=True)
        safe_path(root, year_rel)  # re-check after creation (no symlink swap)
    tmp = os.path.join(directory, f".{name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    fd = open_nofollow(tmp, flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return final


MAX_UNIQUE_TRIES = 1000


def _candidates(rel: str) -> Iterator[str]:
    base, ext = os.path.splitext(rel)
    yield rel
    for n in range(2, MAX_UNIQUE_TRIES + 1):
        yield f"{base}-{n}{ext}"


def write_unique(root: str | os.PathLike[str], rel: str, content: str) -> str:
    """Write ``content`` without ever overwriting; return the final ``rel``.

    The content goes to a hidden temp file first, then is hard-linked to the
    candidate name (``os.link`` fails if it exists, so concurrent writers
    cannot clobber each other). Candidates are ``name.md``, ``name-2.md``, ...
    If the filesystem has no hard links, the candidate is reserved with
    ``O_CREAT|O_EXCL`` and the temp file is renamed over that reservation.
    """
    year_rel = os.path.dirname(rel)
    if year_rel:
        year_dir = safe_path(root, year_rel)
        os.makedirs(year_dir, exist_ok=True)
        safe_path(root, year_rel)
    directory = os.path.dirname(safe_path(root, rel))
    tmp = os.path.join(directory, f".{os.path.basename(rel)}.{secrets.token_hex(8)}.tmp")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    fd = open_nofollow(tmp, flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        use_link = True
        for cand in _candidates(rel):
            final = safe_path(root, cand)
            if use_link:
                try:
                    os.link(tmp, final)
                    return cand
                except FileExistsError:
                    continue
                except OSError:
                    use_link = False
            try:
                rfd = open_nofollow(final, flags, 0o644)
            except FileExistsError:
                continue
            os.close(rfd)
            try:
                os.replace(tmp, final)
            except BaseException:
                try:
                    os.unlink(final)
                except FileNotFoundError:
                    pass
                raise
            return cand
        raise FileExistsError("no free note name")
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def build_content(message_id: int, dt: datetime, kind: str, text: str) -> str:
    """Frontmatter, a blank line, the raw text unchanged, then a trailing newline."""
    return f"{build_frontmatter(message_id, dt, kind)}\n{text}\n"
