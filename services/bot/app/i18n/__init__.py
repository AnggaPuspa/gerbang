"""Message catalogs and ``t(key, **kw)``.

``GERBANG_LANG`` selects the catalog: ``en`` (default) or ``id``. An unknown value
falls back to English and logs one warning. The language is read on every call, so a
process picks up a changed environment variable without a restart of the import graph.

Keys are ``<area>.<NAME>`` (``texts``, ``agent``, ``ui``, ``drive``, ``prompts``). The
legacy modules ``app.texts``, ``app.agent.copy``, ``app.ui.copy`` and ``app.drive.copy``
resolve their attributes through :func:`lazy_namespace`.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable

DEFAULT_LANG = "en"
SUPPORTED = ("en", "id")

_log = logging.getLogger(__name__)
_warned: set[str] = set()


def current_lang() -> str:
    """Active language code, ``en`` when unset or unknown."""
    raw = (os.environ.get("GERBANG_LANG") or "").strip().lower()
    if not raw:
        return DEFAULT_LANG
    if raw in SUPPORTED:
        return raw
    if raw not in _warned:
        _warned.add(raw)
        _log.warning("Unknown GERBANG_LANG %r, using %r", raw, DEFAULT_LANG)
    return DEFAULT_LANG


def catalog(lang: str) -> dict[str, Any]:
    """The full message dict for ``lang`` (``en`` or ``id``)."""
    if lang == "id":
        from app.i18n.id import MESSAGES
    else:
        from app.i18n.en import MESSAGES
    return MESSAGES


def t(key: str, **kw: Any) -> Any:
    """Message for ``key`` in the active language, formatted with ``kw`` when given."""
    message = catalog(current_lang())[key]
    return message.format(**kw) if kw and isinstance(message, str) else message


def messages(namespace: str, lang: str | None = None) -> dict[str, Any]:
    """All messages of one area as ``{NAME: value}``."""
    prefix = f"{namespace}."
    source = catalog(lang or current_lang())
    return {k[len(prefix):]: v for k, v in source.items() if k.startswith(prefix)}


def lazy_namespace(namespace: str) -> Callable[[str], Any]:
    """Module ``__getattr__`` serving the raw (unformatted) messages of one area."""

    def getter(name: str) -> Any:
        try:
            return catalog(current_lang())[f"{namespace}.{name}"]
        except KeyError:
            raise AttributeError(name) from None

    return getter
