"""MediaWorker: one media at a time, text out, no tools."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.media.chain import ProviderCooldowns, run_chain
from app.media.prompts import (
    MediaReading,
    parse_reading,
    strip_think,
    worker_system_prompt,
)
from app.media.providers import OpenRouterVision, groq_vision
from app.media.pdf_scan import OCR_COOLDOWN_NAME, read_pdf_scan
from app.media.providers_audio import OpenRouterAudio, groq_audio, mistral_audio
from app.media.providers_mistral import mistral_ocr, mistral_vision

logger = logging.getLogger(__name__)

# A provider answered 200 with no words: the audio has no speech, so the chain
# stops here instead of paying the next provider for the same silence.
_NO_SPEECH = "\x00no-speech"


class MediaWorker:
    def __init__(
        self,
        settings: Any,
        vision: dict[str, Any],
        cooldowns: ProviderCooldowns | None = None,
        semaphore: asyncio.Semaphore | None = None,
        ocr: Any = None,
        audio: dict[str, Any] | None = None,
    ) -> None:
        self._media = settings.media
        self._vision = vision
        self._cooldowns = cooldowns or ProviderCooldowns()
        self._semaphore = semaphore or asyncio.Semaphore(1)
        self._ocr = ocr
        self._audio = audio or {}

    @property
    def settings(self) -> Any:
        return self._media

    @property
    def lock(self) -> asyncio.Semaphore:
        return self._semaphore

    def _chain_usable(self, names: tuple[str, ...], providers: dict[str, Any]) -> bool:
        return any(
            getattr(providers.get(n), "configured", False) and not self._cooldowns.active(n)
            for n in names
        )

    @property
    def configured(self) -> bool:
        """A vision provider is usable, or an audio one when voice goes to the agent."""
        if self._chain_usable(self._media.vision_chain, self._vision):
            return True
        return bool(self._media.voice_to_agent) and self._chain_usable(
            self._media.audio_chain, self._audio
        )

    async def read_image(
        self,
        data: bytes,
        mime: str,
        caption: str | None = None,
        kind: str = "foto",
        chain: tuple[str, ...] | None = None,
        system: str | None = None,
    ) -> MediaReading | None:
        async with self._semaphore:
            return await self.read_image_unlocked(data, mime, caption, kind, chain, system)

    async def read_image_unlocked(
        self,
        data: bytes,
        mime: str,
        caption: str | None,
        kind: str,
        chain: tuple[str, ...] | None,
        system: str | None,
    ) -> MediaReading | None:
        """One chain run. The caller holds ``lock``."""
        names = chain if chain is not None else self._media.vision_chain

        async def call(provider: Any) -> str:
            raw = await provider.read(
                data, mime=mime, caption=caption, system=system or worker_system_prompt()
            )
            return strip_think(raw)

        raw = await run_chain(names, self._vision, call, self._cooldowns, kind)
        return parse_reading(raw) if raw else None

    async def transcribe(self, audio: bytes, filename: str, content_type: str) -> str | None:
        """Transcript, '' for no speech, None when every provider failed."""
        async with self._semaphore:
            try:
                return await self._transcribe(audio, filename, content_type)
            finally:
                del audio

    async def _transcribe(self, audio: bytes, filename: str, content_type: str) -> str | None:
        async def call(provider: Any) -> str:
            text = (await provider.transcribe(
                audio, filename=filename, content_type=content_type
            )).strip()
            return text or _NO_SPEECH

        raw = await run_chain(
            self._media.audio_chain, self._audio, call, self._cooldowns, "suara"
        )
        if raw is None:
            return None
        return "" if raw == _NO_SPEECH else raw

    async def ocr_unlocked(self, pdf: bytes) -> str:
        """Paid Mistral OCR of a whole PDF; '' when off or failed. The caller holds ``lock``."""
        if self._ocr is None:
            return ""

        async def call(provider: Any) -> str:
            return await provider.read_pdf(pdf)

        name = OCR_COOLDOWN_NAME
        return await run_chain((name,), {name: self._ocr}, call, self._cooldowns, "dokumen-scan") or ""

    async def read_pdf_scan(self, data: bytes) -> MediaReading | None:
        """Scanned PDF via embedded page images, one at a time. Never raises."""
        try:
            return await read_pdf_scan(self, data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("pdf scan failed: %s", type(exc).__name__)
            return None


def build_worker(
    settings: Any, router: Any, http: httpx.AsyncClient | None = None,
    transcriber: Any = None,
) -> MediaWorker | None:
    m = settings.media
    if not m.enabled:
        return None
    vision = {
        "groq": groq_vision(settings, http=http),
        "openrouter": OpenRouterVision(
            router, (m.openrouter_vision_model,), timeout=float(m.timeout_seconds)
        ),
        "mistral": mistral_vision(settings, http=http),
    }
    audio = {
        "openrouter": OpenRouterAudio(transcriber),
        "groq": groq_audio(settings, http=http),
        "mistral": mistral_audio(settings, http=http),
    }
    return MediaWorker(settings, vision, ocr=mistral_ocr(settings, http=http), audio=audio)
