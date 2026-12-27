"""Stream a file to Telegram without loading it into memory."""
from __future__ import annotations

import logging
from typing import Any, BinaryIO

from telegram import InputFile

from app.drive import copy as C
from app.drive.reader import DriveError

log = logging.getLogger(__name__)

UPLOAD_TIMEOUT = 600.0
CAPTION_MAX = 1000


async def send_document(
    bot: Any, chat_id: int, fh: BinaryIO, filename: str, caption: str = ""
) -> None:
    """Upload ``fh`` as a document. The caller owns and closes ``fh``.

    Raises DriveError (TELEGRAM_FAILED) on any Telegram error.
    """
    document = InputFile(fh, filename=filename, read_file_handle=False)
    try:
        await bot.send_document(
            chat_id=chat_id,
            document=document,
            caption=caption[:CAPTION_MAX] or None,
            read_timeout=UPLOAD_TIMEOUT,
            write_timeout=UPLOAD_TIMEOUT,
            connect_timeout=30.0,
            pool_timeout=30.0,
        )
    except Exception as exc:  # noqa: BLE001 - mapped to a user message
        log.warning("send_document failed: %s", type(exc).__name__)
        raise DriveError(C.TELEGRAM_FAILED, "telegram") from None
