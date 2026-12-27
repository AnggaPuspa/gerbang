"""Read a scanned PDF through its embedded page images, one page at a time."""
from __future__ import annotations

import asyncio
from typing import Any

from app.media.pdf_images import PageImage, inspect_pdf
from app.media.prompts import MediaReading, page_system_prompt

OCR_COOLDOWN_NAME = "mistral-ocr"


def merge_readings(readings: list[tuple[int, MediaReading]], max_chars: int) -> MediaReading:
    """Join per-page readings. The first non-empty suggested name wins."""
    many = len(readings) > 1
    desc, text = [], []
    for page, r in readings:
        tag = f"[hal {page}] " if many else ""
        if r.description:
            desc.append(tag + r.description)
        if r.visible_text:
            text.append(tag + r.visible_text)
    name = next((r.name for _p, r in readings if r.name), "")
    return MediaReading("\n".join(desc)[:max_chars], "\n".join(text)[:max_chars], name)


async def _read_pages(worker: Any, images: list[PageImage]) -> list[tuple[int, MediaReading]]:
    cfg = worker.settings
    out: list[tuple[int, MediaReading]] = []
    for image in images:
        reading = await worker.read_image_unlocked(
            image.data, image.mime, None, "dokumen-scan", cfg.doc_chain,
            page_system_prompt(image.page, image.total),
        )
        if reading is not None:
            out.append((image.page, reading))
        elif not out:
            break  # every provider failed on the first page: do not retry the rest
    return out


async def _ocr_reading(worker: Any, data: bytes) -> MediaReading | None:
    markdown = await worker.ocr_unlocked(data)
    if not markdown:
        return None
    return MediaReading("Hasil OCR dokumen scan.", markdown[: worker.settings.result_max_chars], "")


async def read_pdf_scan(worker: Any, data: bytes) -> MediaReading | None:
    """Callers check the local text and size limits first. Never raises."""
    cfg = worker.settings
    async with worker.lock:
        readable, images = await asyncio.to_thread(
            inspect_pdf, data, max_pages=cfg.scan_max_pages,
            max_image_bytes=cfg.image_max_bytes,
        )
        if not readable:
            return None
        readings = await _read_pages(worker, images)
        del images
        if readings:
            return merge_readings(readings, cfg.result_max_chars)
        return await _ocr_reading(worker, data)
