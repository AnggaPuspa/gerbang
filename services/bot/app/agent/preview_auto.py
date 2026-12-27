"""Best-effort preview button after a tool saved a Drive file.

``drive_upload``, ``note_save`` and ``mcp_write_file`` call ``attach_saved`` with the
final Drive path. It reuses ``PreviewService`` and ``preview.attach``, so the URL rides
only on ``ToolContext.preview_buttons`` (never in the tool result or logs). Any problem
(disabled, routine mode, unsupported extension, server error, timeout) yields no button
and no error text: the save itself stays a success.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.agent import preview as pv

log = logging.getLogger(__name__)

AUTO_TIMEOUT = 4.0


def _service(ctx: Any) -> Any:
    bot_data = getattr(ctx, "bot_data", None)
    service = bot_data.get("preview") if isinstance(bot_data, dict) else None
    return service if service is not None and getattr(service, "enabled", False) else None


async def attach_saved(ctx: Any, path: str | None) -> bool:
    """Attach a preview button for a freshly saved Drive file. Never raises."""
    rel = (path or "").strip().strip("/")
    if not rel or getattr(ctx, "mode", "chat") != "chat":
        return False
    kind = pv.preview_type(rel)
    service = _service(ctx)
    if kind is None or service is None:
        return False
    try:
        result = await asyncio.wait_for(service.request(rel), timeout=AUTO_TIMEOUT)
        return pv.attach(ctx, result, kind) is not None
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - a missing button must never fail the save
        log.info("auto preview skipped: %s", type(exc).__name__)
        return False
