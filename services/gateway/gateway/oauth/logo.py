"""Client logo proxy: SSRF-safe fetch, raster-only check, in-memory cache, same-origin serving.

The logo URL comes from a client's metadata document and is never sent to the browser. It is
never logged either (it may carry a query string).
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from gateway.oauth.cimd import CimdError, Resolver, is_public_ip, system_resolver

LOGO_MAX_BYTES = 256 * 1024
LOGO_MAX_URL = 2048
LOGO_TIMEOUT = 3.0
RESOLVE_TIMEOUT = 2.0
CACHE_TTL = 3600.0
NEGATIVE_TTL = 300.0
MAX_ENTRIES = 64
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_NEGATIVE = 256
KEY_RE = re.compile(r"^[0-9a-f]{64}$")
LogoFetcher = Callable[[str, int], Awaitable[bytes]]


def sniff_raster(data: bytes) -> str | None:
    """Content type from magic bytes (PNG, JPEG, WebP, GIF only). The server's Content-Type is ignored."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def valid_logo_url(url: object) -> bool:
    if not isinstance(url, str) or len(url) > LOGO_MAX_URL:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port or 443
    except ValueError:
        return False
    return (parts.scheme == "https" and bool(parts.hostname) and port == 443 and not parts.fragment
            and parts.username is None and parts.password is None)


async def fetch_logo(
    url: str, max_bytes: int = LOGO_MAX_BYTES, *, resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None, timeout: float = LOGO_TIMEOUT,
) -> bytes:
    if not valid_logo_url(url):
        raise CimdError("bad logo url")
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        addresses = await resolver(host, 443)
    if not addresses or not all(is_public_ip(a) for a in addresses):
        raise CimdError("blocked address")
    netloc = f"[{addresses[0]}]" if ":" in addresses[0] else addresses[0]
    request_url = f"https://{netloc}:443{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")
    try:
        async with httpx.AsyncClient(transport=transport, follow_redirects=False, timeout=timeout) as client:
            async with client.stream("GET", request_url, headers={"Host": host, "Accept": "image/*"},
                                     extensions={"sni_hostname": host}) as response:
                if response.status_code != 200:
                    raise CimdError("bad status")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise CimdError("too large")
                    chunks.append(chunk)
    except httpx.HTTPError:
        raise CimdError("fetch failed") from None
    data = b"".join(chunks)
    if sniff_raster(data) is None:
        raise CimdError("not a raster image")
    return data


class LogoCache:
    """Bounded LRU of verified logos keyed by sha256(url), plus a short negative cache."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.items: OrderedDict[str, tuple[bytes, str, float]] = OrderedDict()
        self.failed: OrderedDict[str, float] = OrderedDict()
        self.total = 0

    def get(self, key: str) -> tuple[bytes, str] | None:
        entry = self.items.get(key)
        if entry is None:
            return None
        if entry[2] <= self.clock():
            self._drop(key)
            return None
        self.items.move_to_end(key)
        return entry[0], entry[1]

    def _drop(self, key: str) -> None:
        self.total -= len(self.items.pop(key)[0])

    def put(self, key: str, data: bytes, ctype: str) -> None:
        if key in self.items:
            self._drop(key)
        self.items[key] = (data, ctype, self.clock() + CACHE_TTL)
        self.total += len(data)
        while len(self.items) > MAX_ENTRIES or self.total > MAX_TOTAL_BYTES:
            self._drop(next(iter(self.items)))

    def is_failed(self, key: str) -> bool:
        until = self.failed.get(key)
        if until is None:
            return False
        if until <= self.clock():
            del self.failed[key]
            return False
        return True

    def fail(self, key: str) -> None:
        self.failed[key] = self.clock() + NEGATIVE_TTL
        self.failed.move_to_end(key)
        while len(self.failed) > MAX_NEGATIVE:
            self.failed.popitem(last=False)


async def logo_key(state: Any, url: str | None) -> str | None:
    """Fetch (or reuse) the logo and return its cache key, or None. Never raises."""
    if not url or not valid_logo_url(url):
        return None
    cache: LogoCache = state.logo_cache
    key = hashlib.sha256(url.encode()).hexdigest()
    if cache.get(key) is not None:
        return key
    if cache.is_failed(key):
        return None
    try:
        data = await asyncio.wait_for((state.logo_fetcher or fetch_logo)(url, LOGO_MAX_BYTES), RESOLVE_TIMEOUT)
        ctype = sniff_raster(data) if len(data) <= LOGO_MAX_BYTES else None
        if ctype is None:
            raise CimdError("not a raster image")
        cache.put(key, data, ctype)
        return key
    except Exception:  # the OAuth flow must never fail because of a logo
        cache.fail(key)
        state.log.warning("client logo unavailable")
        return None


async def client_logo(request: Request) -> Response:
    key = request.path_params["key"]
    entry = request.app.state.logo_cache.get(key) if KEY_RE.match(key) else None
    if entry is None:
        return Response("Not found", status_code=404, media_type="text/plain")
    data, ctype = entry
    return Response(data, headers={
        "Content-Type": ctype, "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "private, max-age=3600",
    })


routes = [Route("/client-logo/{key}", client_logo)]
