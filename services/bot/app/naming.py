"""Pure, deterministic file naming. No I/O, no clock, no LLM.

Names are clean kebab-case ASCII built from content. They never carry a
timestamp, a time of day or a Telegram message id (``tg181``).
"""
from __future__ import annotations

import os
import re
import unicodedata

SLUG_MAX_WORDS = 7
SLUG_MAX_LEN = 60

ALLOWED_EXTENSIONS = frozenset(
    {
        ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".pdf",
        ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt",
        ".txt", ".md", ".csv",
    }
)

_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/gif": ".gif",
    "application/pdf": ".pdf",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
}

STOPWORDS = frozenset(
    "yang dan di ke dari untuk dengan pada ini itu atau adalah akan saya aku "
    "kamu kita kami mereka nya juga sudah belum tolong mau ingin harus bisa "
    "ada the a an of to in on for and or is are".split()
)

_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_DATE_TIME_RE = re.compile(
    r"\b\d{4}[-_/.]\d{1,2}[-_/.]\d{1,2}(?:[ T_-]+\d{1,2}[:.\-_]?\d{2}(?:[:.\-_]?\d{2})?)?\b"
    r"|\b\d{1,2}[-/.]\d{1,2}[-/.]\d{4}\b"
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"
    r"|\b(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?:[_-]?\d{4,6})?\b",
)
_TG_RE = re.compile(r"\btg[-_]?\d+\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_GENERIC_RES = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:img|image|pic|picture|photo|foto|dsc|dscn|dcim|pxl|mvimg|vid|video|scan|"
        r"file|doc|document|dokumen|download|attachment|untitled|tanpa[- ]?judul|"
        r"new[- ]?document|unnamed|noname)(?:[-_ ]*[\d()]+)*$",
        r"^(?:img|image|photo|dsc|dscn|pxl|scan|file|doc|document|dokumen|foto)[-_ ]*"
        r"(?:\d[\d\-_ ()a-f]*)$",
        r"^photo[-_ ]*\d.*$",
        r"^(?:img|vid|pxl|dsc)[-_ ]*\d{6,}[\w\-]*$",
        r"^whatsapp[-_ ]*(?:image|video|document|audio).*$",
        r"^screenshot.*$",
        r"^screen[-_ ]?shot.*$",
        r"^tangkapan[-_ ]?layar.*$",
        r"^[\d\-_ ()]+$",
        r"^[0-9a-f]{8,}$",
        r"^(?:document|dokumen)[-_ ]*\(\d+\)$",
        r"^(?:scan|file|photo|foto|image|img)[-_ ]*\(\d+\)$",
    )
)


def _ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return decomposed.encode("ascii", "ignore").decode("ascii")


def _strip_control(text: str) -> str:
    return "".join(ch if ch in " \t" or unicodedata.category(ch)[0] != "C" else " " for ch in text)


def clean_timestamps(text: str) -> str:
    """Remove date/time patterns and ``tg<digits>`` ids; a lone year is kept."""
    out = _DATE_TIME_RE.sub(" ", text)
    return _TG_RE.sub(" ", out)


def slugify(
    text: str,
    max_words: int = SLUG_MAX_WORDS,
    max_len: int = SLUG_MAX_LEN,
    *,
    drop_stopwords: bool = True,
) -> str:
    """Lowercase ASCII kebab-case slug. Empty string when nothing usable remains."""
    t = _strip_control(text or "")
    t = _URL_RE.sub(" ", t)
    t = clean_timestamps(t)
    t = _ascii(t).lower()
    words = [w for w in _NON_ALNUM_RE.split(t) if w]
    if drop_stopwords:
        kept = [w for w in words if w not in STOPWORDS]
        words = kept or words
    words = words[: max(1, int(max_words))]
    out: list[str] = []
    length = 0
    for w in words:
        add = len(w) + (1 if out else 0)
        if length + add > max_len:
            if not out:
                out.append(w[:max_len])
            break
        out.append(w)
        length += add
    return "-".join(out)


def is_generic_filename(name: str) -> bool:
    """True for camera/scanner/messenger style names carrying no meaning."""
    stem = os.path.splitext(os.path.basename(name or ""))[0].strip()
    if not stem:
        return True
    return any(r.match(stem) for r in _GENERIC_RES)


def _ext_for(original_name: str | None, user_filename: str | None, mime_or_ext: str | None) -> str:
    for cand in (user_filename, original_name):
        ext = os.path.splitext(cand or "")[1].lower()
        if ext in ALLOWED_EXTENSIONS:
            return ".jpg" if ext == ".jpeg" else ext
    m = (mime_or_ext or "").strip().lower()
    if m.startswith("."):
        if m in ALLOWED_EXTENSIONS:
            return ".jpg" if m == ".jpeg" else m
    elif m in _MIME_EXT:
        return _MIME_EXT[m]
    return ""


def _name_stem(name: str) -> str:
    return slugify(os.path.splitext(os.path.basename(name))[0], max_words=10, drop_stopwords=False)


def build_upload_filename(
    user_filename: str | None = None,
    title: str | None = None,
    original_name: str | None = None,
    fallback_text: str | None = None,
    mime_or_ext: str | None = None,
    kind: str = "document",
) -> str:
    """Pick a clean file name with an allowed extension.

    Priority: user filename (sanitized) > clean non-generic original name >
    title slug > words from ``fallback_text`` > ``foto`` or ``dokumen``.
    """
    ext = _ext_for(original_name, user_filename, mime_or_ext)
    stem = ""
    if user_filename:
        stem = _name_stem(user_filename)
    if not stem and original_name and not is_generic_filename(original_name):
        stem = _name_stem(original_name)
    if not stem and title:
        stem = slugify(title, drop_stopwords=False)
    if not stem and fallback_text:
        stem = slugify(fallback_text)
    if not stem:
        stem = "foto" if kind in ("photo", "foto", "image") else "dokumen"
    return f"{stem}{ext}"
