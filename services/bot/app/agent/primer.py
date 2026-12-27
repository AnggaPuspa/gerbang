"""A few stable facts the model almost always needs, appended to the system message.

The block holds the active memory banks and, when available, a short
``<profil-pengguna>`` summary from the ``personal`` bank. It changes only when the
PrimerCache refreshes after its TTL, so the system message stays byte-identical in
between. Per-turn data (time, attachments, service status) is not here; it travels
in the dynamic tail of the user message (app/agent/tail.py). Values come from ``PrimerCache`` (TTL, stale-while-refresh). Any failure gives
an empty string or a smaller block, so the agent runs without it.
"""
from __future__ import annotations

import logging

from app.agent.primer_cache import PrimerCache
from app.i18n import t

log = logging.getLogger(__name__)

MAX_BANKS = 12
MAX_HEAD_CHARS = 450  # "System context" lines; the profile block is capped separately
CACHE_KEY = "primer_cache"


def _cache(bot_data: dict) -> PrimerCache:
    cache = bot_data.get(CACHE_KEY)
    if cache is None:
        ttl = getattr(bot_data.get("settings"), "primer_ttl_seconds", 900)
        cache = bot_data[CACHE_KEY] = PrimerCache(ttl)
    return cache


async def build_primer(bot_data: dict | None) -> str:
    """Return the primer text, or an empty string."""
    if not isinstance(bot_data, dict):
        return ""
    try:
        banks, profile = await _cache(bot_data).get(bot_data.get("hindsight"))
        lines: list[str] = []
        if banks:
            lines.append(t("prompts.PRIMER_BANKS", banks=", ".join(banks[:MAX_BANKS])))
        head = (t("prompts.PRIMER_TITLE") + "\n" + "\n".join(f"- {x}" for x in lines))[:MAX_HEAD_CHARS] if lines else ""
        return "\n".join(x for x in (head, profile) if x)
    except Exception as exc:  # noqa: BLE001
        log.info("primer failed: %s", type(exc).__name__)
        return ""
