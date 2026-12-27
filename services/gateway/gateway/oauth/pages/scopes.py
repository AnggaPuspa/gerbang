"""Plain-language scope text and initials for the avatar."""
from __future__ import annotations

from gateway.i18n import t

SCOPE_KEYS = {"mcp": "scope.mcp"}


def describe(scope: str) -> list[tuple[str, str]]:
    """(scope, explanation) pairs; unknown scopes get an empty explanation and are shown verbatim."""
    return [(s, t(SCOPE_KEYS[s]) if s in SCOPE_KEYS else "") for s in scope.split()]


def initials(name: str) -> str:
    words = [w for w in name.split() if any(c.isalnum() for c in w)]
    letters = [next(c for c in w if c.isalnum()) for w in words[:2]]
    return "".join(letters).upper() or "?"
