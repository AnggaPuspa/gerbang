"""HTTP routes of the file preview, all under ``/p/`` and reachable without Bearer.

* ``GET /p/static/{path}``  viewer assets (public, versioned, long cache)
* ``GET /p/{token}``        viewer HTML (per-response CSP nonce)
* ``GET|HEAD /p/{token}/raw``  the file bytes with Range support
* anything else under ``/p/`` answers 404, so it can never fall through to the MCP mount

Range policy (RFC 9110 section 14): one ``bytes`` range (``a-b``, ``a-``, ``-n``) gives 206.
A start at or past the end, or a zero-length suffix, gives 416 with ``Content-Range: bytes */size``.
Several ranges in one header are not supported and are ignored (200 with the full file);
unparsable ranges and other units are ignored too. ``If-Range`` is honoured with the strong
ETag or the exact ``Last-Modified`` value; on mismatch the full file is sent.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import secrets
from collections.abc import Callable
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from app.paths import DriveNotFound, DrivePathError, iso_time
from app.preview.files import (
    OpenedFile,
    PreviewError,
    PreviewForbidden,
    PreviewNotFound,
    PreviewTooLarge,
    open_for_preview,
)
from app.preview.service import PreviewService, log_path
from app.preview.tokens import TokenError

audit = logging.getLogger("bridge.audit")

CHUNK_BYTES = 64 * 1024
ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
STATIC_ROOT = Path(os.path.realpath(Path(__file__).resolve().parent.parent / "static" / "preview"))
VIEWER_TEMPLATE = "viewer.html"

MSG_EXPIRED = "Link pratinjau sudah kedaluwarsa. Minta ulang di chat Telegram."
MSG_FORBIDDEN = "File ini tidak dapat dipratinjau."
MSG_NOT_FOUND = "File tidak ditemukan."
MSG_TOO_LARGE = "File terlalu besar untuk dipratinjau."
MSG_NOT_ALLOWED = "Metode tidak diizinkan."

STATIC_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".wasm": "application/wasm",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}

FRAME_ANCESTORS = "https://web.telegram.org https://*.telegram.org https://telegram.org"
_SAFE_COMMON = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "private, no-store",
}


def viewer_csp(nonce: str) -> str:
    return "; ".join(
        [
            "default-src 'none'",
            # 'wasm-unsafe-eval' lets pdf.js instantiate its image decoders (jbig2, openjpeg, qcms).
            # It does not allow eval(), new Function() or inline scripts.
            f"script-src 'self' 'nonce-{nonce}' 'wasm-unsafe-eval' https://telegram.org",
            # Inline styles are needed by KaTeX, mermaid and docx-preview output. Styles cannot run
            # script, and img-src, font-src and connect-src stay on 'self', so CSS cannot reach a
            # third party either.
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob:",
            "font-src 'self' data:",
            "connect-src 'self'",
            "worker-src 'self' blob:",
            f"frame-ancestors {FRAME_ANCESTORS}",
            "base-uri 'none'",
            "form-action 'none'",
        ]
    )


def _ascii_fallback(name: str) -> str:
    return "".join(c if 32 <= ord(c) < 127 and c not in '"\\%' else "_" for c in name) or "file"


def content_disposition(name: str, attachment: bool) -> str:
    kind = "attachment" if attachment else "inline"
    return f"{kind}; filename=\"{_ascii_fallback(name)}\"; filename*=UTF-8''{quote(name, safe='')}"


def _text_error(status: int, message: str, *, headers: dict[str, str] | None = None) -> Response:
    resp = Response(
        message,
        status_code=status,
        media_type="text/plain",
        headers={**_SAFE_COMMON, "Content-Security-Policy": "sandbox; default-src 'none'"},
    )
    resp.headers["content-type"] = "text/plain; charset=utf-8"
    for k, v in (headers or {}).items():
        resp.headers[k] = v
    return resp


def _html_error(status: int, message: str) -> Response:
    page = (
        '<!doctype html><html lang="id"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Pratinjau</title></head>"
        '<body style="font-family:sans-serif;padding:2rem;text-align:center">'
        f"<p>{html.escape(message)}</p></body></html>"
    )
    return Response(
        page,
        status_code=status,
        media_type="text/html",
        headers={
            **_SAFE_COMMON,
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                f"form-action 'none'; frame-ancestors {FRAME_ANCESTORS}"
            ),
        },
    )


def _method_not_allowed(allow: str) -> Response:
    return Response(status_code=405, headers={"Allow": allow, **_SAFE_COMMON})


# -- Range ------------------------------------------------------------------------------

_RANGE_RE = re.compile(r"^([0-9]{0,18})-([0-9]{0,18})$")


def parse_range(header: str | None, size: int) -> tuple[str, int, int]:
    """Return ``("full", 0, size-1)``, ``("range", start, end)`` or ``("unsatisfiable", 0, 0)``."""
    full = ("full", 0, size - 1)
    if not header:
        return full
    unit, eq, spec = header.strip().partition("=")
    if not eq or unit.strip().lower() != "bytes" or "," in spec:
        return full
    m = _RANGE_RE.match(spec.strip())
    if m is None or (not m.group(1) and not m.group(2)):
        return full
    first, last = m.groups()
    if not first:  # suffix: the final N bytes
        n = int(last)
        if n == 0 or size == 0:
            return ("unsatisfiable", 0, 0)
        return ("range", max(0, size - n), size - 1)
    start = int(first)
    end = int(last) if last else size - 1
    if last and end < start:
        return full  # invalid syntax: ignore the header
    if start >= size:
        return ("unsatisfiable", 0, 0)
    return ("range", start, min(end, size - 1))


def _if_range_ok(header: str | None, opened: OpenedFile) -> bool:
    if header is None:
        return True
    value = header.strip()
    if value.startswith(("W/", "w/")):
        return False
    return value == opened.etag or value == formatdate(opened.mtime_ns / 1e9, usegmt=True)


# -- streaming --------------------------------------------------------------------------


class FileStream(Response):
    """Send ``[start, end]`` of an open fd in 64 KiB chunks and always close the fd."""

    def __init__(
        self, opened: OpenedFile, start: int, end: int, status: int, headers: dict[str, str], *, head: bool
    ) -> None:
        super().__init__(status_code=status, headers=headers)
        self.opened, self.start, self.end, self.head = opened, start, end, head

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await send(
                {"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers}
            )
            if self.head or self.end < self.start:
                await send({"type": "http.response.body", "body": b""})
                return
            async with anyio.create_task_group() as tg:

                async def watch() -> None:
                    while True:
                        message: Message = await receive()
                        if message["type"] == "http.disconnect":
                            tg.cancel_scope.cancel()
                            return

                tg.start_soon(watch)
                await self._pump(send)
                tg.cancel_scope.cancel()
        finally:
            self.opened.close()

    async def _pump(self, send: Send) -> None:
        pos, remaining = self.start, self.end - self.start + 1
        while remaining > 0:
            chunk = await asyncio.to_thread(os.pread, self.opened.fd, min(CHUNK_BYTES, remaining), pos)
            if not chunk:
                break  # file shrank after the headers went out; the short body signals it
            pos += len(chunk)
            remaining -= len(chunk)
            await send({"type": "http.response.body", "body": chunk, "more_body": remaining > 0})
        if remaining > 0:
            await send({"type": "http.response.body", "body": b""})


# -- handlers ---------------------------------------------------------------------------


def make_preview_routes(service: PreviewService) -> list[Route]:
    def deny(kind: str, code: str, path: str = "") -> None:
        audit.info("preview_%s status=rejected code=%s path=%s", kind, code, log_path(path))

    async def authorize(
        request: Request, kind: str, error: Callable[[int, str], Response]
    ) -> tuple[OpenedFile | None, int, Response | None]:
        """Return ``(opened, expiry, None)`` or ``(None, 0, error_response)``."""
        try:
            rel, expiry = service.signer.verify_claims(
                request.path_params["token"], service.clock()
            )
        except TokenError:
            deny(kind, "invalid_or_expired_token")
            return None, 0, error(401, MSG_EXPIRED)
        try:
            return await asyncio.to_thread(open_for_preview, service.policy, rel), expiry, None
        except DriveNotFound:
            deny(kind, "not_found", rel)
            return None, 0, error(404, MSG_NOT_FOUND)
        except (DrivePathError, PreviewForbidden):
            deny(kind, "forbidden", rel)
            return None, 0, error(403, MSG_FORBIDDEN)
        except PreviewNotFound:
            deny(kind, "not_found", rel)
            return None, 0, error(404, MSG_NOT_FOUND)
        except PreviewTooLarge:
            deny(kind, "too_large", rel)
            return None, 0, error(413, MSG_TOO_LARGE)
        except PreviewError:
            deny(kind, "error", rel)
            return None, 0, error(403, MSG_FORBIDDEN)
        except OSError:
            deny(kind, "io_error", rel)
            return None, 0, error(404, MSG_NOT_FOUND)

    async def raw(request: Request) -> Response:
        if request.method not in ("GET", "HEAD"):
            return _method_not_allowed("GET, HEAD")
        opened, _, err = await authorize(request, "raw", _text_error)
        if err is not None:
            return err
        assert opened is not None
        state, start, end = parse_range(request.headers.get("range"), opened.size)
        headers = {
            **_SAFE_COMMON,
            "Content-Type": opened.content_type,
            "Content-Disposition": content_disposition(
                opened.name, request.query_params.get("download") == "1"
            ),
            "Accept-Ranges": "bytes",
            "ETag": opened.etag,
            "Last-Modified": formatdate(opened.mtime_ns / 1e9, usegmt=True),
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "sandbox; default-src 'none'"
            + ("; style-src 'unsafe-inline'" if opened.ext == ".svg" else ""),
        }
        if state == "unsatisfiable":
            opened.close()
            headers.pop("Content-Type")
            headers["Content-Range"] = f"bytes */{opened.size}"
            return Response(status_code=416, headers=headers)
        status = 200
        if state == "range" and _if_range_ok(request.headers.get("if-range"), opened):
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{opened.size}"
        else:
            start, end = 0, opened.size - 1
        headers["Content-Length"] = str(max(0, end - start + 1))
        return FileStream(opened, start, end, status, headers, head=request.method == "HEAD")

    async def viewer(request: Request) -> Response:
        if request.method not in ("GET", "HEAD"):
            return _method_not_allowed("GET, HEAD")
        opened, expiry, err = await authorize(request, "viewer", _html_error)
        if err is not None:
            return err
        assert opened is not None
        opened.close()
        try:
            template = (STATIC_ROOT / VIEWER_TEMPLATE).read_text(encoding="utf-8")
        except OSError:
            return _html_error(404, MSG_NOT_FOUND)
        nonce = secrets.token_urlsafe(18)
        data = {
            "type": opened.category,
            "extension": opened.ext,
            "filename": opened.name,
            "size": opened.size,
            "expires_at": iso_time(expiry),
            "raw_url": f"/p/{quote(request.path_params['token'], safe='')}/raw",
            "static_base": "/p/static/",
        }
        page = template.replace("{{NONCE}}", nonce).replace("{{DATA}}", _script_json(data))
        return Response(
            page,
            media_type="text/html",
            headers={**_SAFE_COMMON, "Content-Security-Policy": viewer_csp(nonce)},
        )

    async def static(request: Request) -> Response:
        if request.method not in ("GET", "HEAD"):
            return _method_not_allowed("GET, HEAD")
        target = resolve_static(request.path_params["path"])
        if target is None:
            return _text_error(404, MSG_NOT_FOUND)
        return FileResponse(
            target,
            media_type=STATIC_TYPES[target.suffix.lower()],
            headers={
                # vendor/ paths carry the library version; viewer.js and viewer.css do not.
                "Cache-Control": "public, max-age=31536000, immutable"
                if request.path_params["path"].startswith("vendor/")
                else "no-cache",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    async def not_found(_: Request) -> Response:
        return _text_error(404, MSG_NOT_FOUND)

    return [
        Route("/p/static/{path:path}", static, methods=ALL_METHODS),
        Route("/p/{token}/raw", raw, methods=ALL_METHODS),
        Route("/p/{token}", viewer, methods=ALL_METHODS),
        Route("/p/{rest:path}", not_found, methods=ALL_METHODS),
    ]


def _script_json(data: dict[str, object]) -> str:
    """JSON that is safe inside a ``<script type="application/json">`` element."""
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def resolve_static(rel: str) -> Path | None:
    """Map a request path to a file inside STATIC_ROOT, or None. Never follows symlinks."""
    if not rel or "\x00" in rel or "\\" in rel or len(rel) > 255:
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return None
    if Path(parts[-1]).suffix.lower() not in STATIC_TYPES:
        return None
    candidate = STATIC_ROOT.joinpath(*parts)
    try:
        if os.path.realpath(candidate) != os.path.normpath(candidate):
            return None  # a symlink somewhere on the way
        if not candidate.is_file():
            return None
    except OSError:
        return None
    return candidate
