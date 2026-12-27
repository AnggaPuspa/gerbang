"""Photo and scanned-document flows through the worker.

The Main Agent only ever receives fenced text from here, never an image.
Nothing is logged except exception type names; nothing is written to disk.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.agent import context as chat_context
from app.agent import copy
from app.agent.runner import AgentRequest
from app.capture.service import sniff_image_mime, telegram_downloader
from app.media.prompts import MediaReading
from app.media.result import format_reading
from app.uploads import snippets as snippet_mod

log = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT_SECONDS = 30.0
SNIPPET_CHARS = 300


def _agent_handlers() -> Any:
    from app.agent import handlers  # lazy: app.agent.handlers imports this module

    return handlers


def _summary(reading: MediaReading) -> str:
    return " ".join(p for p in (reading.description, reading.name) if p)[:SNIPPET_CHARS]


async def _download(context: Any, file_id: str, max_bytes: int) -> bytes | None:
    """Image bytes, or None (after replying is the caller's job)."""
    data, _path = await asyncio.wait_for(
        telegram_downloader(context.bot)(file_id), DOWNLOAD_TIMEOUT_SECONDS
    )
    if len(data) > max_bytes:
        return None
    image = bytes(data)
    del data
    return image


async def _read(worker: Any, context: Any, source: tuple[str, str], caption: str):
    """(reading, error_reply). Bytes are released before returning."""
    file_id, mime = source
    image: bytes | None = None
    try:
        try:
            image = await _download(context, file_id, worker.settings.image_max_bytes)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("image download failed: %s", type(exc).__name__)
            return None, copy.IMAGE_DOWNLOAD_FAILED
        if image is None:
            return None, copy.IMAGE_TOO_BIG
        mime = sniff_image_mime(image, mime)
        return await worker.read_image(image, mime, caption or None), None
    finally:
        image = None


async def photo_via_worker(update: Any, context: Any, worker: Any) -> bool:
    """Handle a photo or image document. False means: run the legacy agent-image path."""
    ah = _agent_handlers()
    message = update.effective_message
    bot_data = context.application.bot_data
    cfg = worker.settings
    source = ah._image_source(message, cfg.image_max_bytes)
    if isinstance(source, str):
        await ah._reply_plain(message, source)
        return True
    caption = (getattr(message, "caption", None) or "").strip()
    item = ah._remember_photo(bot_data, message, source[0], source[1], caption)
    reading, error = await _read(worker, context, source, caption)
    if error is not None:
        await ah._reply_plain(message, error)
        return True
    if reading is None:
        if cfg.legacy_image_to_agent:
            return False
        await ah._reply_plain(message, copy.IMAGE_UNAVAILABLE)
        return True
    if item is not None:
        item.snippet = _summary(reading)
        ah._touch_recent(bot_data, item)
    await _answer(update, context, caption, reading, item)
    return True


async def _answer(update: Any, context: Any, caption: str, reading: MediaReading, item: Any) -> None:
    ah = _agent_handlers()
    message = update.effective_message
    bot_data = context.application.bot_data
    agent = bot_data["agent"]
    now = ah._now(bot_data)
    store = bot_data["store"]
    try:
        recent = chat_context.recent(
            store, now, agent.config.context_turns, agent.config.context_idle_hours,
            summary_ttl_hours=agent.config.summary_ttl_hours,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("context read failed: %s", type(exc).__name__)
        recent = []
    block = format_reading("foto", reading, bot_data["media"].settings.result_max_chars)
    body = (caption or copy.IMAGE_DEFAULT_PROMPT) + block
    body = ah.with_attachment_list(bot_data, getattr(message, "chat_id", None), body)[0]
    req = AgentRequest(text=body, images=(), context=recent)
    result = await ah._run_agent(update, context, req, photo=True, **ah._recent_kw(item))
    if result is None:
        return
    ctx_text = f"{copy.IMAGE_CONTEXT_TAG} {caption}".strip()
    await ah._deliver(message, store, result, context_user_text=ctx_text, now=now, photo=True)


async def maybe_scan_pdf(
    worker: Any, kind: str | None, data: bytes, snippet: str
) -> tuple[str, str]:
    """(snippet, fenced scan block). A PDF with a text layer never reaches a provider."""
    if worker is None or kind != snippet_mod.KIND_PDF:
        return snippet, ""
    cfg = worker.settings
    if len(snippet) >= cfg.scan_min_chars or len(data) > cfg.pdf_max_mb * 1024 * 1024:
        return snippet, ""
    reading = await worker.read_pdf_scan(data)
    if reading is None:
        return snippet, ""
    return _summary(reading), format_reading("dokumen-scan", reading, cfg.result_max_chars)
