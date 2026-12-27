"""Wrap untrusted LMS text in labelled blocks so content cannot pose as instructions.

Everything inside a block is data. ``<`` and ``>`` in the content are replaced by look-alike
single quotation marks, so no marker (real or forged) can open or close a block early.
"""
from __future__ import annotations

import unicodedata

KINDS = frozenset({"tugas", "lampiran", "materi", "pengumuman", "quiz", "nilai"})
TRUNCATED_MARKER = "[... dipotong]"


def neutralize(text: str) -> str:
    """NFKC-fold (so full-width look-alikes become plain) and defang angle brackets."""
    folded = unicodedata.normalize("NFKC", str(text or ""))
    return folded.replace("<", "\u2039").replace(">", "\u203a")


def fence(kind: str, text: str, max_chars: int) -> str:
    """``<isi-KIND>`` block with neutralized content cut to ``max_chars``."""
    if kind not in KINDS:
        raise ValueError("unknown fence kind")
    body = neutralize(text).strip()
    if len(body) > max(0, max_chars):
        body = body[: max(0, max_chars)].rstrip() + "\n" + TRUNCATED_MARKER
    return f"<isi-{kind}>\n{body}\n</isi-{kind}>"
