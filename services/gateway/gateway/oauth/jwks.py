"""Client JWKS retrieval: SSRF-safe fetch, strict shape checks, TTL cache, rate-limited refetch."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from gateway.oauth.cimd import CimdError, Fetcher

MAX_KEYS = 20
MAX_ENTRIES = 200
NEGATIVE_TTL = 60
REFETCH_INTERVAL = 60
MIN_RSA_BITS = 2048
PRIVATE_FIELDS = ("d", "p", "q", "dp", "dq", "qi", "oth", "k")
PUBLIC_FIELDS = ("kty", "kid", "use", "alg", "n", "e", "crv", "x", "y")


def _usable(key: Any) -> dict[str, Any] | None:
    """Return the public fields of a verification key, None to skip it, or raise on private material."""
    if not isinstance(key, dict):
        return None
    if any(f in key for f in PRIVATE_FIELDS):
        raise CimdError("private key material")
    if key.get("use", "sig") != "sig":
        return None
    ops = key.get("key_ops")
    if ops is not None and (not isinstance(ops, list) or "verify" not in ops):
        return None
    kty = key.get("kty")
    if kty == "RSA":
        ok = isinstance(key.get("n"), str) and isinstance(key.get("e"), str)
        ok = ok and len(key["n"]) * 6 >= MIN_RSA_BITS
        ok = ok and key.get("alg", "RS256") == "RS256"
    elif kty == "EC":
        ok = key.get("crv") == "P-256" and isinstance(key.get("x"), str) and isinstance(key.get("y"), str)
        ok = ok and key.get("alg", "ES256") == "ES256"
    else:
        return None
    if not ok or not isinstance(key.get("kid", ""), str):
        return None
    return {f: key[f] for f in PUBLIC_FIELDS if f in key}


def parse_jwks(raw: bytes) -> list[dict[str, Any]]:
    try:
        doc = json.loads(raw)
    except ValueError:
        raise CimdError("bad jwks json") from None
    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, list) or len(keys) > MAX_KEYS:
        raise CimdError("bad jwks shape")
    usable = [k for k in (_usable(key) for key in keys) if k is not None]
    if not usable:
        raise CimdError("no usable jwks key")
    return usable


@dataclass
class _Entry:
    keys: list[dict[str, Any]]
    fetched_at: float


class JwksStore:
    """Per-process cache keyed by jwks_uri. Failures are cached briefly so they cannot hammer the client."""

    def __init__(self, fetcher: Callable[[], Fetcher], clock: Callable[[], float], ttl: int, max_bytes: int) -> None:
        self._fetcher = fetcher
        self._clock = clock
        self._ttl = ttl
        self._max_bytes = max_bytes
        self._entries: dict[str, _Entry] = {}
        self._failed: dict[str, float] = {}

    async def _load(self, uri: str) -> _Entry:
        now = self._clock()
        if self._failed.get(uri, 0) > now:
            raise CimdError("jwks recently failed")
        try:
            keys = parse_jwks(await self._fetcher()(uri, self._max_bytes))
        except CimdError:
            self._failed[uri] = now + NEGATIVE_TTL
            self._trim(self._failed)
            raise
        self._failed.pop(uri, None)
        entry = self._entries[uri] = _Entry(keys, now)
        self._trim(self._entries)
        return entry

    @staticmethod
    def _trim(table: dict[str, Any]) -> None:
        while len(table) > MAX_ENTRIES:
            del table[next(iter(table))]

    async def keys(self, uri: str) -> list[dict[str, Any]]:
        entry = self._entries.get(uri)
        if entry is None or self._clock() - entry.fetched_at >= self._ttl:
            entry = await self._load(uri)
        return entry.keys

    async def refreshed_keys(self, uri: str) -> list[dict[str, Any]]:
        """Refetch for key rotation (kid miss), at most once per REFETCH_INTERVAL per jwks_uri."""
        entry = self._entries.get(uri)
        if entry is not None and self._clock() - entry.fetched_at < REFETCH_INTERVAL:
            return entry.keys
        return (await self._load(uri)).keys
