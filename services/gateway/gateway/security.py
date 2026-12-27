"""Security headers, rate limiting, signed cookies, CSRF and bounded body reading."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections import defaultdict, deque
from collections.abc import Callable
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, hsts: bool = False) -> None:
        self.app = app
        self.defaults = [
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer"),
            (b"cache-control", b"no-store"),
        ]
        if hsts:
            self.defaults.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                present = {k.lower() for k, _ in headers}
                headers.extend(h for h in self.defaults if h[0] not in present)
            await send(message)

        await self.app(scope, receive, wrapped)


class RateLimiter:
    """In-memory sliding window limiter keyed by an arbitrary string."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float]) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = self.clock()
        hits = self._hits[key]
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        if len(self._hits) > 10000:
            self._prune(now)
        return True

    def _prune(self, now: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= now - self.window]:
            del self._hits[key]


def client_ip(request: Request, trust_proxy: bool) -> str:
    """Client address. With trust_proxy only the last X-Forwarded-For hop (added by our proxy) is used."""
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


def _sig(secret: str, value: str) -> str:
    digest = hmac.new(secret.encode(), value.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def sign_value(secret: str, value: str) -> str:
    return f"{value}.{_sig(secret, value)}"


def unsign_value(secret: str, signed: str) -> str | None:
    value, _, sig = signed.rpartition(".")
    if not value or not hmac.compare_digest(sig, _sig(secret, value)):
        return None
    return value


def new_secret(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def csrf_ok(expected: str, supplied: str) -> bool:
    return bool(expected) and hmac.compare_digest(expected.encode(), supplied.encode())


class BodyTooLarge(Exception):
    pass


async def read_body(request: Request, max_bytes: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise BodyTooLarge
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


async def read_form(request: Request, max_bytes: int = 16384) -> dict[str, str]:
    """Parse an urlencoded body (first value per key). Raises BodyTooLarge."""
    body = await read_body(request, max_bytes)
    parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {k: v[0] for k, v in parsed.items()}
