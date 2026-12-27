"""Fence untrusted attachment text (snippets, vision output, file names) as data.

Any angle bracket is replaced, so no spelling of a closing tag (case, spaces,
unicode look-alikes of ``<``/``>`` after NFKC) can end the fenced block.
"""
from __future__ import annotations

import re
import unicodedata

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_NAME_BAD = re.compile(r"[^A-Za-z0-9._ -]+")


def neutralize(text: str, *, flatten: bool = False, limit: int | None = None) -> str:
    """Replace ``<`` and ``>`` and control characters. ``flatten`` also joins lines."""
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("<", "\u2039").replace(">", "\u203a")
    s = _CONTROL.sub("", s)
    if flatten:
        s = re.sub(r"\s+", " ", s).strip()
    if limit is not None:
        s = s[:limit]
    return s


def safe_name(name: str, limit: int = 80) -> str:
    """File name reduced to letters, digits and ``._ -`` so it cannot carry markup."""
    s = _NAME_BAD.sub("_", unicodedata.normalize("NFKC", name or ""))
    return re.sub(r"\s+", " ", s).strip()[:limit] or "-"


_ATTRS_OK = re.compile(r'^[a-z]+="[a-z-]+"$')


def fence(tag: str, body: str, note: str, attrs: str = "") -> str:
    """Fenced block. ``attrs`` is one fixed ``name="value"`` pair, never user text."""
    if attrs and not _ATTRS_OK.match(attrs):
        raise ValueError("attrs must be a fixed name=\"value\" pair")
    opening = f"{tag} {attrs}" if attrs else tag
    return f"\n<{opening}>\n{neutralize(body)}\n</{tag}>\n({note})"
