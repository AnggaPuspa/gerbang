"""Preview links for Drive files: the Web App button shown in Telegram.

The Gerbang Drive MCP server turns a Drive path into a short-lived viewer URL
(``create_preview_link``). The URL is bearer-like, so it never goes into logs,
tool results, chat history or notes: it travels only in ``ToolContext.preview_buttons``
to the final answer keyboard. Logs carry exception type names only.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from app.agent.mcp_client import McpAuthError, McpError, McpUnavailable

log = logging.getLogger(__name__)

TOOL_NAME = "create_preview_link"
MAX_BUTTONS = 3
MAX_URL_LEN = 2048
DEFAULT_TIMEOUT = 15.0
EXPIRES_NOTE = "sekitar 30 menit"

PREVIEW_TYPES: dict[str, str] = {
    ".pdf": "pdf",
    ".md": "markdown",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".gif": "image",
    ".svg": "image",
    ".txt": "text",
    ".json": "text",
    ".yaml": "text",
    ".yml": "text",
    ".py": "text",
    ".ts": "text",
    ".js": "text",
    ".sql": "text",
    ".log": "text",
    ".csv": "csv",
    ".docx": "docx",
    ".xlsx": "xlsx",
}

LABELS: dict[str, str] = {
    "pdf": "Buka PDF",
    "markdown": "Buka Catatan",
    "image": "Buka Gambar",
    "csv": "Buka Tabel",
    "xlsx": "Buka Tabel",
    "docx": "Buka Dokumen",
    "text": "Buka Kode",
}
FALLBACK_LABEL = "Buka File"

UNSUPPORTED = (
    "Format file ini belum bisa dipratinjau di Telegram. "
    "Tawarkan mengirim file-nya saja dengan drive_send."
)

# Full URL form used for the model answer: any https URL ending in a long token.
_ANSWER_URL = re.compile(r"https?://[^\s/<>\"']+/p/[A-Za-z0-9_\-.~%]{16,}")
_BAD_URL_CHARS = re.compile(r"[\s\x00-\x1f\x7f]")


def preview_type(path: str) -> str | None:
    """Preview type of a path by extension, or None when unsupported."""
    ext = os.path.splitext(path or "")[1].lower()
    return PREVIEW_TYPES.get(ext)


def label_for(kind: str | None) -> str:
    return LABELS.get(kind or "", FALLBACK_LABEL)


def is_valid_https_url(url: Any) -> bool:
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LEN:
        return False
    if _BAD_URL_CHARS.search(url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def redact_preview_urls(text: str) -> str:
    """Redact preview URLs in user-visible text.

    Only full URLs (``https://host/p/<long token>``) are rewritten, so ordinary
    links such as ``https://shop.example/p/product-123`` stay intact. Logs use the
    broader bare ``/p/<token>`` rule in ``logging_setup``.
    """
    if not text or "/p/" not in text:
        return text
    return _ANSWER_URL.sub(
        lambda m: m.group(0).split("/p/", 1)[0] + "/p/[REDACTED]", text
    )


@dataclass(frozen=True)
class PreviewButton:
    label: str
    url: str

    def __repr__(self) -> str:  # never show the url
        return f"PreviewButton(label={self.label!r})"


def build_markup(buttons: list[PreviewButton] | tuple[PreviewButton, ...], private: bool) -> InlineKeyboardMarkup | None:
    """One row of Web App buttons (private chat) or plain url buttons (otherwise)."""
    row: list[InlineKeyboardButton] = []
    for b in list(buttons)[:MAX_BUTTONS]:
        if not is_valid_https_url(b.url):
            continue
        if private:
            row.append(InlineKeyboardButton(b.label, web_app=WebAppInfo(url=b.url)))
        else:
            row.append(InlineKeyboardButton(b.label, url=b.url))
    return InlineKeyboardMarkup([row]) if row else None


@dataclass(frozen=True)
class PreviewResult:
    ok: bool
    url: str = ""
    type: str = ""
    filename: str = ""
    reason: str = ""

    def __repr__(self) -> str:  # never show the url
        return f"PreviewResult(ok={self.ok}, type={self.type!r})"


GENERIC_FAIL = "Pratinjau tidak tersedia sekarang."
_REASONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("unknown tool", "tool not found", "method not found", "no such tool"),
     "Fitur pratinjau belum aktif di server Drive."),
    (("unsupported", "not supported", "tidak didukung"), UNSUPPORTED),
    (("protected", "forbidden", "not allowed", "denied", "access"),
     "File ini dilindungi dan tidak bisa dipratinjau."),
    (("not found", "no such file", "does not exist", "missing"),
     "File tidak ditemukan di Drive."),
    (("directory", "is a folder", "not a file"), "Path itu folder, bukan file."),
    (("too large", "too big", "exceeds", "size limit"),
     "File terlalu besar untuk dipratinjau."),
)


def _reason_for(server_text: str) -> str:
    low = (server_text or "").lower()
    for needles, reason in _REASONS:
        if any(n in low for n in needles):
            return reason
    return GENERIC_FAIL


def _fail(reason: str) -> PreviewResult:
    return PreviewResult(False, reason=reason)


class PreviewService:
    def __init__(self, client: Any, enabled: bool = True, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._client = client
        self.enabled = bool(enabled)
        self._timeout = timeout

    async def request(self, path: str) -> PreviewResult:
        if not self.enabled or self._client is None:
            return _fail("Fitur pratinjau dimatikan.")
        try:
            res = await asyncio.wait_for(
                self._client.call_tool(TOOL_NAME, {"path": path}, retry_on_network=False),
                timeout=self._timeout,
            )
        except asyncio.TimeoutError:
            log.warning("preview timeout")
            return _fail("Server pratinjau terlalu lama menjawab.")
        except McpError as exc:
            log.warning("preview failed: %s", type(exc).__name__)
            return _fail(_reason_for(str(exc)))
        except (McpUnavailable, McpAuthError) as exc:
            log.warning("preview failed: %s", type(exc).__name__)
            return _fail("Server Drive tidak bisa dihubungi untuk pratinjau.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - always degrade
            log.warning("preview failed: %s", type(exc).__name__)
            return _fail(GENERIC_FAIL)
        text = getattr(res, "text", "")
        if getattr(res, "is_error", False):
            return _fail(_reason_for(text if isinstance(text, str) else ""))
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return _fail(GENERIC_FAIL)
        if not isinstance(data, dict) or data.get("ok") is not True:
            reason = _reason_for(str(data.get("error", ""))) if isinstance(data, dict) else GENERIC_FAIL
            return _fail(reason)
        url = data.get("url")
        if not is_valid_https_url(url):
            return _fail(GENERIC_FAIL)
        kind = data.get("type") if isinstance(data.get("type"), str) else ""
        name = data.get("filename") if isinstance(data.get("filename"), str) else ""
        return PreviewResult(True, url=url, type=kind, filename=name[:120])


def attach(ctx: Any, result: PreviewResult, fallback_type: str | None = None) -> PreviewButton | None:
    """Add a button for a successful result to the context. No-op in routine mode."""
    if not result.ok or getattr(ctx, "mode", "chat") != "chat":
        return None
    buttons = ctx.preview_buttons
    for existing in buttons:
        if existing.url == result.url:
            return existing
    if len(buttons) >= MAX_BUTTONS:
        return None
    button = PreviewButton(label_for(result.type or fallback_type), result.url)
    buttons.append(button)
    return button
