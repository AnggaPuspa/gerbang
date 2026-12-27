"""Short, safe hints appended to tool errors so the model can fix itself."""
from __future__ import annotations

import difflib
import re
from typing import Iterable

_SAFE = re.compile(r"[^\w.\-/ ]")


def safe_text(value: object, limit: int = 60) -> str:
    """Printable, short version of untrusted text for use inside a message."""
    return _SAFE.sub("", str(value))[:limit].strip()


def closest(name: str, candidates: Iterable[str], n: int = 3) -> list[str]:
    """Names most like ``name``: fuzzy matches first, then same-prefix names."""
    options = list(candidates)
    out = difflib.get_close_matches(name, options, n=n, cutoff=0.55)
    stem = name.split("_", 1)[0] if "_" in name else name[:4]
    for opt in options:
        if len(out) >= n:
            break
        if stem and opt.startswith(stem) and opt not in out:
            out.append(opt)
    return out[:n]


def similar_names(query: str, names: Iterable[str], n: int = 4) -> list[str]:
    """Display names that look like ``query`` (word overlap, then fuzzy)."""
    pool = [x for x in dict.fromkeys(names) if x]
    words = [w for w in query.lower().split() if len(w) > 2]
    hits = [x for x in pool if any(w in x.lower() for w in words)]
    for x in difflib.get_close_matches(query, pool, n=n, cutoff=0.4):
        if x not in hits:
            hits.append(x)
    return hits[:n]


def did_you_mean(query: str, names: Iterable[str], n: int = 4) -> str:
    """`` Mungkin: a, b.`` or an empty string when nothing is close."""
    found = similar_names(query, names, n)
    return f" Mungkin: {', '.join(found)}." if found else ""


def schema_hint(schema: dict, limit: int = 300) -> str:
    """One-line parameter summary: ``Parameter: path (string, wajib), mode (enum: a|b)``."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not props:
        return ""
    required = set(schema.get("required") or [])
    parts = []
    for key, spec in list(props.items())[:8]:
        spec = spec if isinstance(spec, dict) else {}
        kind = str(spec.get("type") or "any")
        if isinstance(spec.get("enum"), list):
            kind = "pilih: " + "|".join(str(v) for v in spec["enum"][:6])
        parts.append(f"{safe_text(key, 30)} ({kind}, {'wajib' if key in required else 'opsional'})")
    return ("Parameter: " + ", ".join(parts))[:limit]
