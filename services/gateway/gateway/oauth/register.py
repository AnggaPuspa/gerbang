"""RFC 7591 dynamic client registration."""
from __future__ import annotations

import json
import secrets
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from gateway.oauth.clients import hash_secret
from gateway.oauth.redirects import validate_redirect_list
from gateway.security import BodyTooLarge, client_ip, read_body

MAX_BODY = 8192
EVICT_GRACE = 3600  # an unused client younger than this is never evicted
GRANTS = {"authorization_code", "refresh_token"}
METHODS = {"none", "client_secret_basic", "client_secret_post"}


def _error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status)


def _validate(settings: Any, meta: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    uris = validate_redirect_list(settings, meta.get("redirect_uris"))
    if uris is None:
        return None, "redirect_uris missing or not allowed"
    grants = meta.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or not grants or not set(grants) <= GRANTS or "authorization_code" not in grants:
        return None, "unsupported grant_types"
    if meta.get("response_types", ["code"]) != ["code"]:
        return None, "unsupported response_types"
    method = meta.get("token_endpoint_auth_method", "none")
    if method not in METHODS:
        return None, "unsupported token_endpoint_auth_method"
    name = meta.get("client_name", "MCP client")
    if not isinstance(name, str):
        return None, "client_name must be a string"
    name = "".join(c for c in name if c.isprintable())[:100].strip() or "MCP client"
    return {"redirect_uris": uris, "grant_types": grants, "auth_method": method, "name": name}, ""


def _make_room(state: Any, now: float) -> bool:
    """Only clients that never got a token count toward the cap. When full, evict the oldest
    unused client that is past a short grace period, so a flood cannot block registration for long."""
    state.db.execute("DELETE FROM clients WHERE token_issued=0 AND created_at<?",
                     (now - state.settings.dcr_client_expiry_days * 86400,))
    unused = state.db.one("SELECT COUNT(*) AS n FROM clients WHERE token_issued=0")["n"]
    if unused < state.settings.max_dcr_clients:
        return True
    return state.db.execute(
        "DELETE FROM clients WHERE client_id=(SELECT client_id FROM clients WHERE token_issued=0 AND created_at<?"
        " ORDER BY created_at LIMIT 1)", (now - EVICT_GRACE,)) > 0


async def register(request: Request) -> JSONResponse:
    state = request.app.state
    if not state.register_limiter.allow(client_ip(request, state.settings.trust_proxy)):
        return _error("temporarily_unavailable", "Too many requests", 429)
    try:
        body = await read_body(request, MAX_BODY)
        meta = json.loads(body)
    except BodyTooLarge:
        return _error("invalid_client_metadata", "Request too large", 413)
    except ValueError:
        return _error("invalid_client_metadata", "Body must be JSON")
    if not isinstance(meta, dict):
        return _error("invalid_client_metadata", "Body must be a JSON object")
    valid, problem = _validate(state.settings, meta)
    if valid is None:
        return _error("invalid_client_metadata", problem)
    now = state.clock()
    if not _make_room(state, now):
        return _error("temporarily_unavailable", "Client limit reached", 429)
    client_id = secrets.token_urlsafe(24)
    secret = secrets.token_urlsafe(32) if valid["auth_method"] != "none" else None
    state.db.execute(
        "INSERT INTO clients(client_id, secret_hash, client_name, redirect_uris, grant_types, auth_method,"
        " created_at) VALUES (?,?,?,?,?,?,?)",
        (client_id, hash_secret(secret) if secret else None, valid["name"], json.dumps(valid["redirect_uris"]),
         json.dumps(valid["grant_types"]), valid["auth_method"], now),
    )
    out: dict[str, Any] = {
        "client_id": client_id, "client_id_issued_at": int(now), "client_name": valid["name"],
        "redirect_uris": valid["redirect_uris"], "grant_types": valid["grant_types"],
        "response_types": ["code"], "token_endpoint_auth_method": valid["auth_method"],
    }
    if secret:
        out.update(client_secret=secret, client_secret_expires_at=0)
    return JSONResponse(out, status_code=201)


routes = [Route("/register", register, methods=["POST"])]
