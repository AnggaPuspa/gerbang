"""Voice notes through the worker (MEDIA_VOICE_TO_AGENT=true).

The Main Agent receives only a fenced transcript as text, never audio. Decision:
when this flow handles a message, capture is NOT run for it, so there is never a
duplicate voice note. The agent can offer to save with its own note tool. When
every transcription provider fails, the normal capture path runs instead, so the
user keeps the usual note flow with its retry button.

Nothing here logs transcripts, captions, file names or audio; only exception names.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app import texts
from app.agent import context as chat_context
from app.agent.runner import AgentRequest
from app.capture import handlers as capture_handlers
from app.capture.service import audio_format, check_audio, telegram_downloader
from app.media.result import format_transcript
from app.uploads.fence import neutralize
from app.uploads.telegram_stream import MAX_TELEGRAM_BYTES

log = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT_SECONDS = 60.0
VOICE_MAX_CHARS = 3000  # transcript cap inside the fence
HISTORY_CHARS = 300  # transcript prefix kept in the chat history line
VOICE_PREFIX = "[Pesan suara]"
VOICE_CONTEXT_TAG = "[suara]"


def _agent_handlers() -> Any:
    from app.agent import handlers  # lazy: app.agent.handlers imports this module

    return handlers


def _voice_ref(message: Any) -> Any:
    voice = getattr(message, "voice", None)
    return voice if voice is not None else getattr(message, "audio", None)


def _limit_reply(settings: Any, duration: int | None, size: int | None) -> str | None:
    """Rejection text for an over-limit audio from Telegram metadata, else None."""
    max_bytes = min(settings.capture_audio_max_bytes, MAX_TELEGRAM_BYTES)
    if duration is not None and duration > settings.capture_audio_max_seconds:
        return texts.CAPTURE_AUDIO_TOO_LONG.format(limit=settings.capture_audio_max_seconds)
    if not check_audio(
        duration, size, max_seconds=settings.capture_audio_max_seconds, max_bytes=max_bytes
    ):
        return texts.CAPTURE_AUDIO_TOO_BIG.format(limit=f"{max_bytes / 1_048_576:g}")
    return None


async def _transcribe(worker: Any, context: Any, file_id: str, mime: str | None, max_bytes: int):
    """(transcript, too_big). transcript None means every step failed."""
    audio: bytes | None = None
    try:
        data, path = await asyncio.wait_for(
            telegram_downloader(context.bot)(file_id), DOWNLOAD_TIMEOUT_SECONDS
        )
        if len(data) > max_bytes:
            return None, True
        audio = bytes(data)
        del data
        filename, content_type = audio_format(path, mime)
        return await worker.transcribe(audio, filename, content_type), False
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("voice transcription failed: %s", type(exc).__name__)
        return None, False
    finally:
        audio = None


def _history_line(transcript: str) -> str:
    return f"{VOICE_CONTEXT_TAG} {neutralize(transcript, flatten=True)[:HISTORY_CHARS]}"


async def _answer(update: Any, context: Any, transcript: str, worker: Any) -> None:
    ah = _agent_handlers()
    message = update.effective_message
    bot_data = context.application.bot_data
    agent = bot_data["agent"]
    store = bot_data["store"]
    now = ah._now(bot_data)
    try:
        recent = chat_context.recent(
            store, now, agent.config.context_turns, agent.config.context_idle_hours,
            summary_ttl_hours=agent.config.summary_ttl_hours,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("context read failed: %s", type(exc).__name__)
        recent = []
    limit = min(VOICE_MAX_CHARS, worker.settings.result_max_chars * 2)
    block = format_transcript(transcript, limit)
    body, item = ah.with_attachment_list(bot_data, getattr(message, "chat_id", None), f"{VOICE_PREFIX}\n{block}")
    req = AgentRequest(text=body, images=(), context=recent)
    result = await ah._run_agent(update, context, req, photo=False, **ah._recent_kw(item))
    if result is None:
        return
    await ah._deliver(
        message, store, result, context_user_text=_history_line(transcript), now=now, photo=False
    )


async def voice_via_worker(update: Any, context: Any, worker: Any) -> None:
    """Handle a voice or audio message routed to the agent."""
    ah = _agent_handlers()
    message = update.effective_message
    media = _voice_ref(message)
    if message is None or media is None:
        return
    settings = context.application.bot_data["settings"]
    rejected = _limit_reply(
        settings, getattr(media, "duration", None), getattr(media, "file_size", None)
    )
    if rejected is not None:
        await ah._reply_plain(message, rejected)
        return
    max_bytes = min(settings.capture_audio_max_bytes, MAX_TELEGRAM_BYTES)
    transcript, too_big = await _transcribe(
        worker, context, media.file_id, getattr(media, "mime_type", None), max_bytes
    )
    if too_big:
        await ah._reply_plain(
            message, texts.CAPTURE_AUDIO_TOO_BIG.format(limit=f"{max_bytes / 1_048_576:g}")
        )
    elif transcript is None:
        await capture_handlers.capture_media(update, context)  # normal note flow + retry
    elif not transcript:
        await ah._reply_plain(message, texts.CAPTURE_NO_SPEECH)
    else:
        await _answer(update, context, transcript, worker)
