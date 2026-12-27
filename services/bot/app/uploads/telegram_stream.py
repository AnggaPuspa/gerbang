"""Stream a Telegram file without a temp file on disk or the whole file in memory."""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Callable

import httpx

log = logging.getLogger(__name__)

CHUNK = 64 * 1024
MAX_TELEGRAM_BYTES = 20 * 1024 * 1024
TOO_BIG_TEXT = "File lebih dari 20 MB, tidak bisa diambil bot. Kirim yang lebih kecil."


class TelegramFileError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


async def open_telegram_stream(
    bot: Any,
    file_id: str,
    http: httpx.AsyncClient,
    *,
    max_bytes: int = MAX_TELEGRAM_BYTES,
) -> tuple[Callable[[], AsyncIterator[bytes]], int]:
    """Return ``(factory, size)``. Each ``factory()`` call yields a fresh stream.

    Raises ``TelegramFileError`` (Indonesian message) when the file is too big or
    cannot be fetched.
    """
    try:
        tg_file = await bot.get_file(file_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("telegram get_file failed: %s", type(exc).__name__)
        raise TelegramFileError("Gagal mengambil file dari Telegram.") from None
    size = getattr(tg_file, "file_size", None)
    if not isinstance(size, int) or isinstance(size, bool):
        size = None
    if size is not None and size > max_bytes:
        raise TelegramFileError(TOO_BIG_TEXT)
    url = getattr(tg_file, "file_path", None)

    if isinstance(url, str) and url.startswith(("http://", "https://")):
        async def stream() -> AsyncIterator[bytes]:
            total = 0
            async with http.stream("GET", url) as resp:
                if resp.status_code != 200:
                    raise TelegramFileError("Gagal mengambil file dari Telegram.")
                async for chunk in resp.aiter_bytes(CHUNK):
                    total += len(chunk)
                    if total > max_bytes:
                        raise TelegramFileError(TOO_BIG_TEXT)
                    yield chunk

        if size is None:
            raise TelegramFileError("Ukuran file tidak diketahui, tidak bisa diunggah.")
        return stream, size

    # Local Bot API server or odd path: fall back to an in-memory download.
    try:
        data = bytes(await tg_file.download_as_bytearray())
    except Exception as exc:  # noqa: BLE001
        log.warning("telegram download failed: %s", type(exc).__name__)
        raise TelegramFileError("Gagal mengambil file dari Telegram.") from None
    if len(data) > max_bytes:
        raise TelegramFileError(TOO_BIG_TEXT)

    async def memory() -> AsyncIterator[bytes]:
        for i in range(0, len(data), CHUNK):
            yield data[i : i + CHUNK]

    return memory, len(data)


async def fetch_prefix(
    bot: Any, file_id: str, http: httpx.AsyncClient, limit: int
) -> bytes:
    """Read at most ``limit`` bytes from the start of a Telegram file."""
    factory, _size = await open_telegram_stream(bot, file_id, http)
    out = bytearray()
    gen = factory()
    try:
        async for chunk in gen:
            out += chunk
            if len(out) >= limit:
                break
    finally:
        await gen.aclose()
    return bytes(out[:limit])
