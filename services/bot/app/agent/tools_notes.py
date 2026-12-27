"""Agent note tool: ``note_save`` saves text through the capture service.

The agent has no Telegram message id, so each agent note gets a synthetic id
(see ``next_agent_note_id``). The note is a normal capture: same file layout,
same ``captured_messages`` row, so it shows up in /last and /undo.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any

from app.agent.preview_auto import attach_saved
from app.agent.tools import Risk, Tool, ToolContext
from app.capture.service import CaptureOutcome
from app.capture.writer import source_override

log = logging.getLogger(__name__)

NOTE_MIN_CHARS = 1
NOTE_MAX_CHARS = 4000
AGENT_SOURCE = "agent"
STATUS_NOTE = "📝 Menyimpan catatan…"
SAVED_TEXT = "Catatan tersimpan: {path}"
ERR_EMPTY = "Error: teks catatan kosong"
ERR_TOO_LONG = f"Error: teks catatan maksimal {NOTE_MAX_CHARS} karakter"
ERR_NO_SERVICE = "Error: layanan catatan tidak tersedia"

# Synthetic ids live in [AGENT_ID_BASE, 2**63). Telegram message ids are 32-bit
# (< 2**31), so they can never reach 2**40. The id is the current time in
# microseconds since the epoch plus 2**40 (about 1.1e12 + 1.8e15, far inside
# SQLite's signed 64-bit INTEGER). Ids stay positive because the delete and undo
# callbacks only accept ``\d+``.
AGENT_ID_BASE = 2**40
_id_lock = threading.Lock()
_last_id = 0


def next_agent_note_id(now: datetime, store: Any = None) -> int:
    """Return a unique synthetic id: time-derived, strictly increasing per process,
    and skipped forward if the store already holds it."""
    global _last_id
    with _id_lock:
        candidate = AGENT_ID_BASE + int(now.timestamp() * 1_000_000)
        candidate = max(candidate, _last_id + 1)
        while store is not None and store.capture_exists(candidate):
            candidate += 1
        _last_id = candidate
        return candidate


def _service_and_store(bot_data: dict) -> tuple[Any, Any]:
    service = bot_data.get("capture_service")
    store = bot_data.get("store") or getattr(service, "_store", None)
    return service, store


async def save_agent_note(
    bot_data: dict, text: str, now: datetime, title: str | None = None
) -> CaptureOutcome:
    """Save ``text`` as a ``text`` note with front matter ``source: agent``.

    Raises ``ValueError`` for empty or over-long text and ``RuntimeError`` when
    the capture service is missing. Other failures come back as the outcome.
    """
    clean = (text or "").strip()
    if len(clean) < NOTE_MIN_CHARS:
        raise ValueError(ERR_EMPTY)
    if len(clean) > NOTE_MAX_CHARS:
        raise ValueError(ERR_TOO_LONG)
    service, store = _service_and_store(bot_data)
    if service is None:
        raise RuntimeError(ERR_NO_SERVICE)
    message_id = next_agent_note_id(now, store)
    with source_override(AGENT_SOURCE):
        return await service.save_text(message_id, clean, now, title=title or None)


def _title(value: Any) -> str | None:
    t = " ".join(str(value or "").split())[:120]
    return t or None


async def _note_save(ctx: ToolContext, args: dict) -> str:
    try:
        outcome = await save_agent_note(
            ctx.bot_data, args.get("text", ""), ctx.now, _title(args.get("title"))
        )
    except ValueError as exc:
        return str(exc)
    except RuntimeError as exc:
        return str(exc)
    if outcome.saved or outcome.path:
        if outcome.path:
            await attach_saved(ctx, outcome.path)
        return SAVED_TEXT.format(path=outcome.path)
    return f"Error: {outcome.message or 'catatan gagal disimpan'}"


def build_note_tools() -> list[Tool]:
    return [
        Tool(
            name="note_save",
            description=(
                "Simpan teks sebagai catatan di Second Brain (file markdown). "
                "Pakai saat pengguna minta mencatat atau menyimpan sesuatu. "
                "Isi title dengan judul singkat deskriptif 3 sampai 7 kata "
                "(dipakai sebagai nama file). Setelah menyimpan, sebut path-nya; tombol Buka "
                "muncul otomatis."
            ),
            schema={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Isi catatan, 1 sampai 4000 karakter.",
                    },
                    "title": {
                        "type": "string",
                        "description": (
                            "Judul singkat 3 sampai 7 kata, tanpa tanggal atau jam."
                        ),
                    },
                },
                "required": ["text"],
            },
            risk=Risk.WRITE,
            handler=_note_save,
            status=STATUS_NOTE,
            group="note",
        )
    ]
