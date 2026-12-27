"""Principal resolution for the resource server (OAuth access tokens and static keys)."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import JSONResponse

from gateway.config import Settings
from gateway.oauth.store import hash_token


@dataclass(frozen=True)
class Principal:
    kind: str  # "oauth" or "static"
    label: str  # safe for logs
    client_id: str | None = None


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and value else None


def _static_index(settings: Settings, token: str) -> int | None:
    digest = hashlib.sha256(token.encode()).digest()
    found: int | None = None
    for index, key in enumerate(settings.static_api_keys):  # no early exit
        if hmac.compare_digest(hashlib.sha256(key.encode()).digest(), digest):
            found = index
    return found


def resolve_principal(request: Request) -> Principal | None:
    """Return the caller, or None for missing, unknown, expired, revoked or wrong-audience tokens."""
    state = request.app.state
    token = bearer_token(request)
    if token is None:
        return None
    index = _static_index(state.settings, token)
    if index is not None:
        return Principal("static", f"static:{index}")
    row = state.db.one(
        "SELECT client_id, resource, expires_at, revoked FROM access_tokens WHERE token_hash=?",
        (hash_token(token),),
    )
    if row is None or row["revoked"]:
        return None
    if state.clock() > row["expires_at"] + state.settings.clock_skew_seconds:
        return None
    if row["resource"] != state.settings.resource:
        return None
    return Principal("oauth", hashlib.sha256(row["client_id"].encode()).hexdigest()[:12], row["client_id"])


def challenge_response(settings: Settings, presented: bool) -> JSONResponse:
    """401 with an RFC 9728 challenge. Identical for every failure reason."""
    parts = [f'resource_metadata="{settings.public_base_url}/.well-known/oauth-protected-resource"',
             f'scope="{" ".join(settings.scopes)}"']
    if presented:
        parts.insert(0, 'error="invalid_token"')
    return JSONResponse(
        {"error": "unauthorized"}, status_code=401,
        headers={"WWW-Authenticate": "Bearer " + ", ".join(parts), "Cache-Control": "no-store"},
    )
