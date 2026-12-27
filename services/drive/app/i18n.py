"""Tool message helper: ``t(key, **kw)`` with ``GERBANG_LANG=en|id`` (default ``en``).

An unknown value falls back to English and logs one warning. The variable is read on
every call. Catalogs live in ``app/i18n_en.py`` and ``app/i18n_id.py``.
"""
from __future__ import annotations

import logging
import os
from typing import Any

DEFAULT_LANG = "en"
SUPPORTED = ("en", "id")

_log = logging.getLogger("bridge.i18n")
_warned: set[str] = set()


def current_lang() -> str:
    raw = (os.environ.get("GERBANG_LANG") or "").strip().lower()
    if not raw:
        return DEFAULT_LANG
    if raw in SUPPORTED:
        return raw
    if raw not in _warned:
        _warned.add(raw)
        _log.warning("Unknown GERBANG_LANG %r, using %r", raw, DEFAULT_LANG)
    return DEFAULT_LANG


def catalog(lang: str) -> dict[str, str]:
    if lang == "id":
        from app.i18n_id import MESSAGES
    else:
        from app.i18n_en import MESSAGES
    return MESSAGES


def t(key: str, **kw: Any) -> str:
    """Message for ``key`` in the active language, formatted with ``kw`` when given."""
    message = catalog(current_lang())[key]
    return message.format(**kw) if kw else message
