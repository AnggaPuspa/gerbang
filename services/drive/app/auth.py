"""Bearer-token middleware for the MCP endpoint."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterable

from starlette.types import ASGIApp, Receive, Scope, Send


def _digest(value: bytes) -> bytes:
    # Hashing first makes compare_digest run on equal-length inputs, so response
    # timing does not reveal the token length either.
    return hashlib.sha256(value).digest()


class BearerAuthMiddleware:
    """Require ``Authorization: Bearer <token>`` on every HTTP request except exempt paths."""

    def __init__(
        self,
        app: ASGIApp,
        token: str,
        exempt_paths: Iterable[str] = ("/health",),
        exempt_prefixes: Iterable[str] = (),
    ) -> None:
        if not token:
            raise ValueError("Bearer token must not be empty")
        self.app = app
        self._expected = _digest(token.encode("utf-8"))
        self._exempt = frozenset(exempt_paths)
        self._exempt_prefixes = tuple(exempt_prefixes)

    def _is_exempt(self, path: str) -> bool:
        if path in self._exempt:
            return True
        # Prefix match is exact and case-sensitive; dot segments and backslashes are never
        # exempt, so "/p/../mcp" cannot be used to smuggle a request past the check.
        return (
            any(path.startswith(prefix) for prefix in self._exempt_prefixes)
            and "\\" not in path
            and ".." not in path.split("/")
        )

    def _authorized(self, scope: Scope) -> bool:
        header = b""
        for name, value in scope.get("headers", ()):
            if name == b"authorization":
                header = value
                break
        scheme, _, credentials = header.strip().partition(b" ")
        credentials = credentials.strip()
        if scheme.lower() != b"bearer" or not credentials:
            return False
        return hmac.compare_digest(_digest(credentials), self._expected)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http" and self._is_exempt(scope["path"]):
            await self.app(scope, receive, send)
            return
        if self._authorized(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return  # websocket or anything else: refuse by closing without accepting
        body = json.dumps({"error": "unauthorized"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b'Bearer realm="drive-mcp"'),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
