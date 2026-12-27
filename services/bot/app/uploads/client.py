"""HTTP client for the gerbang-drive upload endpoint.

``PUT {base}/upload?path=...&on_conflict=rename`` with the raw bytes as the body.
The URL, token, path and body are never logged; only exception type names.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import AsyncIterator, Callable

import httpx

log = logging.getLogger(__name__)

# Retry only when the write cannot have happened. A timeout or lost response after the
# body was sent may mean the file exists, and on_conflict=rename would then create
# "name-2". 503 means the server refused the request before handling it.
RETRY_STATUSES = frozenset({503})
RETRY_BACKOFF_SECONDS = 1.0

_MESSAGES = {
    "bad_request": "Permintaan unggah ditolak server Drive.",
    "bad_path": "Path tujuan di Drive tidak valid.",
    "empty_body": "File kosong, tidak ada yang diunggah.",
    "unauthorized": "Token server Drive ditolak. Cek DRIVE_MCP_TOKEN.",
    "protected_path": "Folder tujuan dilindungi dan tidak boleh ditulis. Pilih folder lain.",
    "symlink_not_allowed": "Folder tujuan tidak boleh berupa symlink. Pilih folder lain.",
    "upload_disabled": "Unggah di server Drive sedang dimatikan (DRIVE_WRITE_ENABLED).",
    "method_not_allowed": "Server Drive tidak menerima metode unggah ini.",
    "conflict": "Nama file sudah dipakai di folder itu.",
    "conflict_exhausted": "Nama file sudah dipakai di folder itu dan semua variasi nama terpakai.",
    "too_large": "File terlalu besar untuk server Drive.",
    "extension_not_allowed": "Jenis file ini tidak diizinkan untuk diunggah ke Drive.",
    "content_mismatch": "Isi file tidak cocok dengan ekstensinya, jadi ditolak server Drive.",
    "internal_error": "Server Drive error saat menyimpan. Coba lagi sebentar lagi.",
}
_STATUS_CODES = {405: "method_not_allowed", 401: "unauthorized", 413: "too_large", 415: "extension_not_allowed"}
ERR_NETWORK = "Server Drive tidak bisa dihubungi. Coba lagi sebentar lagi."
ERR_TIMEOUT = "Unggah ke Drive kehabisan waktu. Coba lagi."
ERR_UNKNOWN = "Unggah ke Drive gagal."
ERR_BAD_RESPONSE = "Server Drive membalas dengan format yang tidak dikenal."


class UploadError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class UploadResult:
    path: str
    name: str
    size: int
    status: str
    requested_path: str


# Opens a fresh byte stream each call, so a retry re-reads the source.
SourceFactory = Callable[[], AsyncIterator[bytes]]


def _error_from_response(resp: httpx.Response) -> UploadError:
    code = ""
    try:
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            code = data["error"][:40]
    except Exception:  # noqa: BLE001 - non-JSON error body
        code = ""
    if not code:
        code = _STATUS_CODES.get(resp.status_code, "internal_error" if resp.status_code >= 500 else "bad_request")
    message = _MESSAGES.get(code) or (_MESSAGES["internal_error"] if resp.status_code >= 500 else ERR_UNKNOWN)
    return UploadError(code, message, resp.status_code in RETRY_STATUSES)


class DriveUploader:
    """Owns an httpx client. One upload at a time."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 120.0,
        http: httpx.AsyncClient | None = None,
        backoff_seconds: float = RETRY_BACKOFF_SECONDS,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout_seconds
        self._owns_http = http is None
        self.http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=10.0), follow_redirects=False
        )
        self._backoff = backoff_seconds
        self._sem = asyncio.Semaphore(1)

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()

    async def upload(
        self, path: str, source: SourceFactory, size: int | None = None
    ) -> UploadResult:
        """Upload ``source`` to Drive ``path``. ``on_conflict`` is always ``rename``."""
        async with self._sem:
            last: UploadError | None = None
            for attempt in (0, 1):
                try:
                    return await asyncio.wait_for(self._once(path, source, size), self._timeout)
                except UploadError as exc:
                    last = exc
                    if not exc.retryable or attempt == 1:
                        raise
                except asyncio.TimeoutError:
                    raise UploadError("timeout", ERR_TIMEOUT) from None
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    log.warning("drive upload connect error: %s", type(exc).__name__)
                    last = UploadError("network", ERR_NETWORK, True)
                    if attempt == 1:
                        raise last from None
                except httpx.HTTPError as exc:
                    log.warning("drive upload network error: %s", type(exc).__name__)
                    raise UploadError("network", ERR_NETWORK) from None
                await asyncio.sleep(self._backoff)
            raise last or UploadError("unknown", ERR_UNKNOWN)

    async def _once(self, path: str, source: SourceFactory, size: int | None) -> UploadResult:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/octet-stream",
        }
        if size is not None:
            headers["Content-Length"] = str(int(size))
        resp = await self.http.request(
            "PUT",
            f"{self._base}/upload",
            params={"path": path, "on_conflict": "rename"},
            headers=headers,
            content=source(),
        )
        if resp.status_code not in (200, 201):
            raise _error_from_response(resp)
        try:
            data = resp.json()
            final = data["path"]
            if not isinstance(final, str) or not final:
                raise ValueError
            name = data.get("name")
            return UploadResult(
                path=final,
                name=name if isinstance(name, str) and name else final.rsplit("/", 1)[-1],
                size=int(data.get("size") or 0),
                status=str(data.get("status") or "created"),
                requested_path=str(data.get("requested_path") or path),
            )
        except Exception:  # noqa: BLE001
            raise UploadError("bad_response", ERR_BAD_RESPONSE) from None
