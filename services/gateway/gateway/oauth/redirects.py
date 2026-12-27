"""Redirect URI validation shared by DCR and CIMD."""
from __future__ import annotations

from urllib.parse import urlsplit

from gateway.config import Settings

LOOPBACK = ("localhost", "127.0.0.1", "::1")


def valid_redirect_syntax(uri: str) -> bool:
    if not isinstance(uri, str) or len(uri) > 2048 or any(c.isspace() or ord(c) < 32 for c in uri):
        return False
    try:
        parts = urlsplit(uri)
        host = parts.hostname
        parts.port  # noqa: B018 (raises on a bad port)
    except ValueError:
        return False
    if not host or parts.fragment or parts.username is not None or parts.password is not None:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and host in LOOPBACK


def _prefix_match(uri: str, prefix: str) -> bool:
    if uri == prefix:
        return True
    return uri.startswith(prefix) and (prefix.endswith("/") or uri[len(prefix)] in "/?")


def redirect_allowed(settings: Settings, uri: str) -> bool:
    """Syntax valid and permitted by the allowlist (loopback always permitted)."""
    if not valid_redirect_syntax(uri):
        return False
    parts = urlsplit(uri)
    if parts.scheme == "http" or settings.allow_any_https_redirect:
        return True
    return any(_prefix_match(uri, p) for p in settings.allowed_redirect_prefixes)


def validate_redirect_list(settings: Settings, uris: object) -> list[str] | None:
    if not isinstance(uris, list) or not 1 <= len(uris) <= 10:
        return None
    if not all(isinstance(u, str) and redirect_allowed(settings, u) for u in uris):
        return None
    return list(uris)
