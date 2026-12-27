"""Shared fakes for the upload tests: Telegram file host, Drive-MCP /upload, PDF/DOCX builders."""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import httpx

from app.agent.tools import ToolContext
from app.uploads.client import DriveUploader

NOW = datetime(2025, 3, 4, 5, 6, tzinfo=timezone.utc)
TG_HOST = "api.telegram.org"
TOKEN = "drive-token-ZZ9"
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 200


def make_pdf(text: str, pages: int = 1) -> bytes:
    """A tiny valid PDF with ``text`` on each page."""
    objs: list[bytes] = []
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(pages))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode())
    font_id = 3 + 2 * pages
    for i in range(pages):
        content_id = 4 + 2 * i
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        stream = f"BT /F1 12 Tf 20 200 Td ({text} {i + 1}) Tj ET".encode()
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % n + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


def make_docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
        f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


class FakeDrive:
    """Serves Telegram files and records /upload calls. Use ``.client()`` for httpx."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.uploads: list[dict[str, Any]] = []
        self.upload_status = 201
        self.upload_json: dict | None = None
        self.statuses: list[int] = []  # scripted upload statuses, consumed first
        self.status_name = "created"

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == TG_HOST:
            data = self.files.get(request.url.path)
            if data is None:
                return httpx.Response(404)
            return httpx.Response(200, content=data)
        body = await request.aread()
        params = dict(request.url.params)
        self.uploads.append(
            {
                "method": request.method,
                "path": request.url.path,
                "params": params,
                "headers": dict(request.headers),
                "body": body,
            }
        )
        status = self.statuses.pop(0) if self.statuses else self.upload_status
        if status >= 400:
            return httpx.Response(status, json=self.upload_json or {"error": "internal_error", "message": "x"})
        data = self.upload_json or {
            "status": self.status_name,
            "path": params["path"],
            "requested_path": params["path"],
            "name": params["path"].rsplit("/", 1)[-1],
            "size": len(body),
            "sha256": "0" * 64,
        }
        return httpx.Response(status, json=data)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def uploader(self, **kw: Any) -> DriveUploader:
        kw.setdefault("backoff_seconds", 0)
        return DriveUploader("http://drive-mcp:8000", TOKEN, http=self.client(), **kw)

    def bot(self) -> Any:
        return FakeTgBot(self)


class FakeTgFile:
    def __init__(self, fid: str, drive: FakeDrive) -> None:
        self.file_id = fid
        data = drive.files.get(f"/file/bot/{fid}", b"")
        self.file_size = len(data)
        self.file_path = f"https://{TG_HOST}/file/bot/{fid}"
        self._data = data

    async def download_as_bytearray(self) -> bytearray:
        return bytearray(self._data)


class FakeTgBot:
    def __init__(self, drive: FakeDrive) -> None:
        self.drive = drive
        self.actions: list[Any] = []

    async def get_file(self, file_id: str) -> FakeTgFile:
        return FakeTgFile(file_id, self.drive)

    async def send_chat_action(self, chat_id: Any, action: Any, **kw: Any) -> bool:
        return True


def tool_ctx(bot: Any, bot_data: dict, chat_id: int = 1, recent: Any = None) -> ToolContext:
    ctx = ToolContext(bot_data, bot, chat_id, NOW, "chat")
    ctx.recent = recent
    return ctx


def settings(**kw: Any) -> SimpleNamespace:
    base = dict(
        drive_upload_max_mb=20,
        bridge_db_path="",
        snippet_max_chars=1500,
        snippet_pdf_pages=3,
        snippet_pdf_max_mb=6,
        capture_image_max_bytes=5_000_000,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def arun(fn):
    """Run an async test with asyncio.run (the suite has no asyncio plugin)."""
    import asyncio
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        return asyncio.run(fn(*a, **k))

    return wrapper
