"""Client ID Metadata Documents with an SSRF-safe fetcher (pinned resolved IP, no redirects)."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

Resolver = Callable[[str, int], Awaitable[list[str]]]
Fetcher = Callable[[str, int], Awaitable[bytes]]

_BLOCKED_V6 = tuple(ipaddress.ip_network(n) for n in ("64:ff9b::/96", "2002::/16", "2001::/32", "100::/64"))
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class CimdError(Exception):
    """Any failure to obtain a valid metadata document."""


def is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_ip(str(ip.ipv4_mapped))
        if any(ip in net for net in _BLOCKED_V6):
            return False
    elif ip in _CGNAT:
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_loopback)


def validate_cimd_url(url: str) -> tuple[str, int]:
    """Return (host, port) for an acceptable client_id URL or raise CimdError."""
    try:
        parts = urlsplit(url)
        port = parts.port or 443
    except ValueError:
        raise CimdError("bad url") from None
    if parts.scheme != "https" or not parts.hostname or len(url) > 2048:
        raise CimdError("bad url")
    if parts.username is not None or parts.password is not None or parts.fragment or parts.query:
        raise CimdError("bad url")
    if not parts.path:
        raise CimdError("bad url")
    if any(seg in (".", "..") for seg in parts.path.split("/")) or "%2e" in parts.path.lower():
        raise CimdError("bad url")
    if port != 443:
        raise CimdError("bad port")
    return parts.hostname, port


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise CimdError("dns failure") from None
    return [str(info[4][0]) for info in infos]


async def fetch_cimd(
    url: str, max_bytes: int, *, resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None, timeout: float = 5.0,
) -> bytes:
    host, port = validate_cimd_url(url)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        addresses = await resolver(host, port)
    if not addresses or not all(is_public_ip(a) for a in addresses):
        raise CimdError("blocked address")
    pinned = addresses[0]
    netloc = f"[{pinned}]" if ":" in pinned else pinned
    path = urlsplit(url).path
    request_url = f"https://{netloc}:{port}{path}"
    headers = {"Host": host, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(transport=transport, follow_redirects=False, timeout=timeout) as client:
            async with client.stream("GET", request_url, headers=headers,
                                     extensions={"sni_hostname": host}) as response:
                if response.status_code != 200:
                    raise CimdError("bad status")
                if "json" not in response.headers.get("content-type", "").lower():
                    raise CimdError("bad content type")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise CimdError("too large")
                    chunks.append(chunk)
    except httpx.HTTPError:
        raise CimdError("fetch failed") from None
    return b"".join(chunks)


SHARED_SECRET_METHODS = frozenset({"client_secret_basic", "client_secret_post", "client_secret_jwt"})
SIGNING_ALGS = ("RS256", "ES256")


@dataclass(frozen=True)
class AuthProfile:
    """Client authentication methods this gateway can actually use for a CIMD client."""

    methods: tuple[str, ...]
    algs: tuple[str, ...]
    jwks_uri: str | None


def _declared_methods(doc: dict[str, Any]) -> tuple[str | None, list[str]]:
    single = doc.get("token_endpoint_auth_method")
    plural = doc.get("token_endpoint_auth_methods_supported")
    if single is not None and not isinstance(single, str):
        raise CimdError("bad auth method")
    if plural is not None and (not isinstance(plural, list) or len(plural) > 20
                               or not all(isinstance(m, str) for m in plural)):
        raise CimdError("bad auth method")
    if SHARED_SECRET_METHODS & ({single} | set(plural or [])):
        raise CimdError("shared secret auth method")  # draft-ietf-oauth-client-id-metadata-document 4.1
    return single, (plural if plural is not None else [single or "none"])


def _key_discovery(doc: dict[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """jwks_uri (None when private_key_jwt is unusable) and the permitted signing algorithms."""
    if "jwks" in doc and "jwks_uri" in doc:
        raise CimdError("jwks and jwks_uri both present")
    uri = doc.get("jwks_uri")
    alg = doc.get("token_endpoint_auth_signing_alg")
    try:
        if not isinstance(uri, str):
            raise CimdError("no jwks_uri")  # inline jwks is deliberately not supported
        validate_cimd_url(uri)
    except CimdError:
        return None, ()
    if alg is None:
        return uri, SIGNING_ALGS
    return (uri, (alg,)) if alg in SIGNING_ALGS else (None, ())


def auth_profile(doc: dict[str, Any]) -> AuthProfile:
    if "client_secret" in doc or "client_secret_expires_at" in doc:
        raise CimdError("secret in document")
    _, declared = _declared_methods(doc)
    methods = [m for m in ("none", "private_key_jwt") if m in declared]
    uri, algs = _key_discovery(doc)
    if uri is None:
        methods = [m for m in methods if m != "private_key_jwt"]
    if not methods:
        raise CimdError("no usable auth method")
    return AuthProfile(tuple(methods), algs, uri)


def parse_document(url: str, raw: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(raw)
    except ValueError:
        raise CimdError("bad json") from None
    if not isinstance(doc, dict) or doc.get("client_id") != url:
        raise CimdError("client_id mismatch")
    auth_profile(doc)
    return doc
