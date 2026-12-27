"""Authenticated streaming upload of binary files: ``PUT|POST /upload?path=...``.

The body is the raw file (no multipart). Chunks are written straight into a hidden temp
file in the destination folder, so memory stays flat and nothing is staged in /tmp. The
final name is claimed with a no-clobber ``link`` (see ``UploadSession``). This is a plain
HTTP route behind the same Bearer middleware as MCP; it is not an MCP tool.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from app.paths import DriveNotFound
from app.writer import (
    DriveProtectedError,
    DriveSymlinkError,
    DriveWriter,
    DriveWriteError,
    UploadConflict,
    UploadSession,
)

audit = logging.getLogger("bridge.audit")
log = logging.getLogger("bridge")

CHUNK_BYTES = 64 * 1024
SNIFF_BYTES = 16
# Registered for every method so the MCP mount cannot turn a wrong method into a 404;
# the handler answers 405 itself.
UPLOAD_ROUTE_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
CONFLICT_MODES = ("rename", "overwrite", "reject")

_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"heif"}
_OLE = bytes.fromhex("D0CF11E0A1B11AE1")
_TEXT_EXTS = {".txt", ".md", ".csv"}


class UploadError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _ext(name: str) -> str:
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


def sniff(ext: str, head: bytes) -> tuple[bool, str | None]:
    """Check the leading bytes against the claimed extension.

    Returns ``(ok, detected_content_type)``. Extensions without a rule pass unchecked.
    Text formats are checked per chunk for NUL bytes by the caller, not here.
    """
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff"), "image/jpeg"
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n"), "image/png"
    if ext == ".gif":
        return head[:6] in (b"GIF87a", b"GIF89a"), "image/gif"
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP", "image/webp"
    if ext == ".heic":
        return head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS, "image/heic"
    if ext == ".pdf":
        return head.startswith(b"%PDF-"), "application/pdf"
    if ext in (".docx", ".xlsx", ".pptx"):
        # Only the ZIP signature is checked; the archive is not parsed.
        return head.startswith(b"PK\x03\x04"), "application/zip"
    if ext in (".doc", ".xls", ".ppt"):
        return head.startswith(_OLE), "application/x-ole-storage"
    return True, None


def _json(status: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(body, status_code=status)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return _json(status, {"error": code, "message": message})


def _log_path(path: str) -> str:
    return repr(path[:200])


def _reject(code: str, path: str, size: int) -> None:
    audit.info("upload status=rejected code=%s path=%s size=%d", code, _log_path(path), size)


def make_upload_endpoint(
    writer: DriveWriter | None,
) -> Callable[[Request], Awaitable[Response]]:
    async def upload(request: Request) -> Response:
        if request.method not in ("PUT", "POST"):
            # Registered for every method so the MCP mount cannot answer with a 404.
            return Response(status_code=405, headers={"Allow": "PUT, POST"})
        if writer is None:
            _reject("upload_disabled", request.query_params.get("path", ""), 0)
            return _error(
                403, "upload_disabled", "Upload is disabled. Set DRIVE_WRITE_ENABLED=true."
            )
        raw_path = request.query_params.get("path", "")
        seen = 0
        session: UploadSession | None = None
        try:
            parts, mode = _validate_request(writer, request, raw_path)
            name = parts[-1]
            ext = _ext(name)
            textual = ext in _TEXT_EXTS
            sha = hashlib.sha256()
            head = b""
            detected: str | None = None
            async for body in request.stream():
                for i in range(0, len(body), CHUNK_BYTES):
                    chunk = body[i : i + CHUNK_BYTES]
                    seen += len(chunk)
                    if seen > writer.upload_max_bytes:
                        raise UploadError(413, "too_large", _too_large(writer))
                    if textual and b"\x00" in chunk:
                        raise UploadError(415, "content_mismatch", _MISMATCH)
                    sha.update(chunk)
                    if session is None:
                        head += chunk
                        if len(head) < SNIFF_BYTES:
                            continue
                        detected = _check_head(ext, head)
                        session = await _begin(writer, parts)
                        await asyncio.to_thread(session.write, head)
                        head = b""
                    else:
                        await asyncio.to_thread(session.write, chunk)
            if seen == 0:
                raise UploadError(400, "empty_body", "Request body is empty.")
            if session is None:
                detected = _check_head(ext, head)
                session = await _begin(writer, parts)
                await asyncio.to_thread(session.write, head)
            final, status = await asyncio.to_thread(session.commit, mode)
        except UploadError as exc:
            _reject(exc.code, raw_path, seen)
            return _error(exc.status, exc.code, exc.message)
        except ClientDisconnect:
            _reject("client_disconnect", raw_path, seen)
            return _error(400, "bad_request", "Client disconnected during upload.")
        except asyncio.CancelledError:
            _reject("cancelled", raw_path, seen)
            raise
        except UploadConflict as exc:
            _reject(exc.code, raw_path, seen)
            return _error(409, exc.code, str(exc))
        except DriveProtectedError as exc:
            _reject("protected_path", raw_path, seen)
            return _error(403, "protected_path", str(exc))
        except DriveSymlinkError as exc:
            _reject("symlink_not_allowed", raw_path, seen)
            return _error(403, "symlink_not_allowed", str(exc))
        except (DriveWriteError, DriveNotFound) as exc:
            _reject("bad_path", raw_path, seen)
            return _error(400, "bad_path", str(exc))
        except Exception:
            log.exception("upload failed")
            _reject("internal_error", raw_path, seen)
            return _error(500, "internal_error", "Upload failed.")
        finally:
            if session is not None:
                session.abort()  # no-op after a successful commit
        requested = "/".join(parts)
        final_rel = "/".join([*parts[:-1], final])
        audit.info(
            "upload status=%s path=%s requested=%s size=%d sha256=%s",
            status, _log_path(final_rel), _log_path(requested), seen, sha.hexdigest(),
        )
        body_out: dict[str, Any] = {
            "status": status,
            "path": final_rel,
            "requested_path": requested,
            "name": final,
            "requested_name": name,
            "size": seen,
            "sha256": sha.hexdigest(),
        }
        if detected:
            body_out["content_type_detected"] = detected
        return _json(201, body_out)

    return upload


_MISMATCH = "File content does not match the file extension."


def _too_large(writer: DriveWriter) -> str:
    return f"File is too large. Limit is {writer.upload_max_bytes} bytes."


def _check_head(ext: str, head: bytes) -> str | None:
    ok, detected = sniff(ext, head)
    if not ok:
        raise UploadError(415, "content_mismatch", _MISMATCH)
    return detected


async def _begin(writer: DriveWriter, parts: list[str]) -> UploadSession:
    return await asyncio.to_thread(writer.begin_upload, parts)


def _validate_request(
    writer: DriveWriter, request: Request, raw_path: str
) -> tuple[list[str], str]:
    """Check everything knowable before the body is read."""
    if not raw_path:
        raise UploadError(400, "bad_request", "Query parameter 'path' is required.")
    q = request.query_params
    mode = q.get("on_conflict")
    flag = q.get("overwrite")
    if mode is not None and mode not in CONFLICT_MODES:
        raise UploadError(
            400, "bad_request", f"on_conflict must be one of: {', '.join(CONFLICT_MODES)}."
        )
    if flag is not None and flag.lower() not in ("true", "false", "1", "0"):
        raise UploadError(400, "bad_request", "overwrite must be true or false.")
    overwrite = flag is not None and flag.lower() in ("true", "1")
    if mode is None:
        mode = "overwrite" if overwrite else "rename"
    elif (flag is not None) and overwrite != (mode == "overwrite"):
        raise UploadError(400, "bad_request", "on_conflict and overwrite contradict each other.")
    try:
        parts = writer._need_parts(raw_path)
        writer._check_protected(parts, include_parents=False)
    except DriveProtectedError:
        raise
    except DriveWriteError as exc:
        raise UploadError(400, "bad_path", str(exc)) from None
    if _ext(parts[-1]) not in writer.upload_extensions:
        raise UploadError(
            415,
            "extension_not_allowed",
            f"File type {_ext(parts[-1]) or '(no extension)'} is not allowed. "
            f"Allowed: {', '.join(writer.upload_extensions)}",
        )
    cl = request.headers.get("content-length")
    if cl is not None:
        if not cl.isascii() or not cl.isdigit():
            raise UploadError(400, "bad_request", "Invalid Content-Length header.")
        if int(cl) > writer.upload_max_bytes:
            raise UploadError(413, "too_large", _too_large(writer))
    return parts, mode
