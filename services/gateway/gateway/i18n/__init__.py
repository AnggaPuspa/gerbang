"""Gateway message catalogs and ``t(key, **kw)``.

``GERBANG_LANG`` selects ``en`` (default) or ``id``. An unknown value falls back to
English and logs one warning. The variable is read on every call.
"""
from __future__ import annotations

import logging
import os
from typing import Any

DEFAULT_LANG = "en"
SUPPORTED = ("en", "id")

_log = logging.getLogger("gateway.i18n")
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
        from gateway.i18n.id import MESSAGES
    else:
        from gateway.i18n.en import MESSAGES
    return MESSAGES


def t(key: str, **kw: Any) -> str:
    """Message for ``key`` in the active language, formatted with ``kw`` when given."""
    message = catalog(current_lang())[key]
    return message.format(**kw) if kw else message
