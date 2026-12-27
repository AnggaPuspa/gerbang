"""Shared secret detector for the session trace and the session summary.

Matches real token shapes only, so ordinary Drive paths such as
``kuliah/skripsi-bab-1.md`` or ``catatan/risk-register.md`` pass untouched.
"""
from __future__ import annotations

import re

_PREFIXED = re.compile(r"(?<![A-Za-z0-9])(?:sk|gsk|nvapi|ghp|xox[bp])[-_]([A-Za-z0-9_\-]{16,})")
_AWS = re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])")
_JWT = re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}(?:\.[A-Za-z0-9_\-]*)?")
_OPAQUE = re.compile(r"(?<![A-Za-z0-9+_\-])[A-Za-z0-9+]{32,}(?![A-Za-z0-9+_\-]|\.[A-Za-z0-9])")
_ASSIGN = re.compile(r"(?:token|password|sandi|api[_ -]?key|secret)\s*[:=]\s*\S+", re.IGNORECASE)


def _mixed(run: str) -> bool:
    """A real token has a digit or both letter cases; a plain word does not."""
    return any(c.isdigit() for c in run) or (run != run.lower() and run != run.upper())


def is_secret(text: str) -> bool:
    if _AWS.search(text) or _JWT.search(text) or _ASSIGN.search(text):
        return True
    for m in _PREFIXED.finditer(text):
        tail = m.group(1)
        # A hyphenated slug of plain lowercase words is a name, not a token.
        if not re.search(r"[-_]", tail) or _mixed(tail):
            return True
    return any(_mixed(m.group(0)) for m in _OPAQUE.finditer(text))
