"""Guarded in-memory download of one LMS file.

Same rules as the bot's materials download (gerbang-bot app/lms/materials.py and
client.download_file): https on exactly the LMS host, token only in the POST body,
no redirects, size cap enforced from Content-Length and while streaming. Nothing is
written to disk. The URL and the token are never logged or put in an exception.
"""
from __future__ import annotations

import httpx

from app.i18n import t
from app.lms_live.client import LiveClient, LmsLiveError, same_origin


async def download_file(client: LiveClient, url: str, max_bytes: int) -> bytes:
    """Return the file bytes, or raise LmsLiveError."""
    if not same_origin(url, client.base_url):
        raise LmsLiveError(t("lms.file_refused"), "foreignhost")
    chunks: list[bytes] = []
    total = 0
    async with client.limiter:
        try:
            async with client.http.stream("POST", url, data={"token": client.token}) as response:
                if 300 <= response.status_code < 400:
                    raise LmsLiveError(t("lms.file_refused"), "redirect")
                if response.status_code != 200:
                    raise LmsLiveError(t("lms.unavailable"), f"http{response.status_code}")
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > max_bytes:
                    raise LmsLiveError(t("lms.file_refused"), "toolarge")
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise LmsLiveError(t("lms.file_refused"), "toolarge")
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise LmsLiveError(t("lms.unavailable"), type(exc).__name__) from None
    return b"".join(chunks)
