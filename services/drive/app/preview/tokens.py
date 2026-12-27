"""Stateless signed preview tokens (no database).

Format: ``base64url(payload) "." base64url(HMAC-SHA256(key, base64url(payload)))`` where the
payload is compact JSON ``{"v":1,"p":<canonical path>,"e":<expiry epoch>,"n":<random nonce>}``.
A token is bound to exactly one file path and is valid while ``now < e``.

Clock rule: there is no tolerance after expiry (``now >= e`` is expired). A token whose
expiry lies further in the future than the maximum TTL plus ``FUTURE_SKEW_SECONDS`` is
rejected, so a leaked key cannot mint effectively eternal links with a bogus ``e``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets

VERSION = 1
MAX_TOKEN_CHARS = 8192
MAX_TTL_SECONDS = 1440 * 60
FUTURE_SKEW_SECONDS = 60
_KEY_CONTEXT = b"drive-mcp/preview/v1"
_MAC_BYTES = hashlib.sha256().digest_size


class TokenError(Exception):
    """Base class. The message is for logs only and is never shown to clients."""


class InvalidToken(TokenError):
    pass


class ExpiredToken(TokenError):
    pass


def derive_key(bearer_token: str, explicit_key: str = "") -> bytes:
    """Signing key: ``explicit_key`` if set, else a subkey derived from the bearer token."""
    if explicit_key:
        return explicit_key.encode("utf-8")
    return hmac.new(bearer_token.encode("utf-8"), _KEY_CONTEXT, hashlib.sha256).digest()


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    if not text.isascii():
        raise InvalidToken("not ascii")
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise InvalidToken("bad base64") from None
    if _b64e(data) != text:  # reject non-canonical encodings
        raise InvalidToken("non-canonical base64")
    return data


class TokenSigner:
    def __init__(self, key: bytes) -> None:
        if len(key) < 16:
            raise ValueError("signing key is too short")
        self._key = key

    def _mac(self, payload_b64: str) -> bytes:
        return hmac.new(self._key, payload_b64.encode("ascii"), hashlib.sha256).digest()

    def sign(self, path: str, ttl_seconds: int, now: float) -> tuple[str, int]:
        """Return ``(token, expiry_epoch)`` for one canonical relative path."""
        if not 0 < ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError("ttl out of range")
        expiry = int(now) + int(ttl_seconds)
        payload = json.dumps(
            {"v": VERSION, "p": path, "e": expiry, "n": secrets.token_hex(8)},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        body = _b64e(payload)
        return f"{body}.{_b64e(self._mac(body))}", expiry

    def verify(self, token: str, now: float) -> str:
        """Return the bound path or raise ``InvalidToken`` / ``ExpiredToken``."""
        return self.verify_claims(token, now)[0]

    def verify_claims(self, token: str, now: float) -> tuple[str, int]:
        """Like ``verify`` but also return the expiry epoch."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            raise InvalidToken("bad length")
        body, dot, mac_b64 = token.partition(".")
        if not dot or not body or "." in mac_b64:
            raise InvalidToken("bad shape")
        mac = _b64d(mac_b64)
        if len(mac) != _MAC_BYTES or not hmac.compare_digest(mac, self._mac(body)):
            raise InvalidToken("bad signature")
        try:
            data = json.loads(_b64d(body))
        except (ValueError, RecursionError):
            raise InvalidToken("bad payload") from None
        if not isinstance(data, dict) or data.get("v") != VERSION:
            raise InvalidToken("bad version")
        path, expiry, nonce = data.get("p"), data.get("e"), data.get("n")
        if (
            not isinstance(path, str)
            or not path
            or not isinstance(nonce, str)
            or not isinstance(expiry, int)
            or isinstance(expiry, bool)
        ):
            raise InvalidToken("bad fields")
        if now >= expiry:
            raise ExpiredToken("expired")
        if expiry - now > MAX_TTL_SECONDS + FUTURE_SKEW_SECONDS:
            raise InvalidToken("expiry too far ahead")
        return path, expiry
