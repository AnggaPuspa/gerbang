"""Token endpoint: authorization_code and refresh_token grants."""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from gateway.oauth import pkce, store
from gateway.oauth.client_auth import ClientAuthError, authenticate
from gateway.oauth.clients import Client
from gateway.security import BodyTooLarge, client_ip, read_form

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def error(code: str, description: str, status: int = 400) -> JSONResponse:
    headers = dict(NO_STORE)
    if status == 401:
        headers["WWW-Authenticate"] = 'Basic realm="token"'
    return JSONResponse({"error": code, "error_description": description}, status_code=status, headers=headers)


async def authenticate_client(request: Request, form: dict[str, str]) -> Client | JSONResponse:
    """Authenticate the client or return the OAuth error response (see client_auth.authenticate)."""
    try:
        return await authenticate(request, form)
    except ClientAuthError as exc:
        return error(exc.code, exc.description, exc.status)


def _issue(request: Request, client: Client, resource: str, scope: str, family_id: str) -> JSONResponse:
    s = request.app.state
    body = store.issue_pair(
        s.db, client_id=client.client_id, resource=resource, scope=scope, family_id=family_id,
        now=s.clock(), access_ttl=s.settings.access_token_ttl, refresh_ttl=s.settings.refresh_token_ttl,
        with_refresh="refresh_token" in client.grant_types,
    )
    return JSONResponse(body, headers=NO_STORE)


def _code_grant(request: Request, client: Client, form: dict[str, str]) -> JSONResponse:
    s = request.app.state
    code, verifier, uri = form.get("code", ""), form.get("code_verifier", ""), form.get("redirect_uri", "")
    if not code or not verifier or not uri:
        return error("invalid_request", "code, redirect_uri and code_verifier are required")
    grant, reused = store.consume_code(s.db, code)
    bad = error("invalid_grant", "Invalid authorization code")
    if grant is None or reused or grant.client_id != client.client_id or s.clock() >= grant.expires_at:
        return bad
    if grant.redirect_uri != uri or not pkce.verify(verifier, grant.code_challenge):
        return bad
    if form.get("resource") and form["resource"] != grant.resource:
        return error("invalid_target", "resource does not match the authorization")
    return _issue(request, client, grant.resource, grant.scope, grant.family_id)


def _refresh_grant(request: Request, client: Client, form: dict[str, str]) -> JSONResponse:
    s = request.app.state
    token = form.get("refresh_token", "")
    if not token:
        return error("invalid_request", "refresh_token is required")
    h = store.hash_token(token)
    row = s.db.one("SELECT * FROM refresh_tokens WHERE token_hash=?", (h,))
    bad = error("invalid_grant", "Invalid refresh token")
    if row is None or row["client_id"] != client.client_id:
        return bad
    if row["used_at"] is not None:
        store.revoke_family(s.db, row["family_id"])
        s.log.warning("refresh token reuse detected, family revoked")
        return bad
    now = s.clock()
    if row["revoked"] or now >= row["expires_at"]:
        return bad
    if form.get("resource") and form["resource"] != row["resource"]:
        return error("invalid_target", "resource does not match the authorization")
    scope = form.get("scope") or row["scope"]
    if not set(scope.split()) <= set(row["scope"].split()):
        return error("invalid_scope", "scope exceeds the original grant")
    if s.db.execute("UPDATE refresh_tokens SET used_at=? WHERE token_hash=? AND used_at IS NULL", (now, h)) == 0:
        store.revoke_family(s.db, row["family_id"])
        return bad
    return _issue(request, client, row["resource"], scope, row["family_id"])


async def token(request: Request) -> JSONResponse:
    s = request.app.state
    if not s.token_limiter.allow(client_ip(request, s.settings.trust_proxy)):
        return error("temporarily_unavailable", "Too many requests", 429)
    try:
        form = await read_form(request)
    except BodyTooLarge:
        return error("invalid_request", "Request too large", 413)
    client = await authenticate_client(request, form)
    if isinstance(client, JSONResponse):
        return client
    grant = form.get("grant_type")
    if grant not in client.grant_types:
        return error("unsupported_grant_type", "grant_type not supported for this client")
    if grant == "authorization_code":
        return _code_grant(request, client, form)
    return _refresh_grant(request, client, form)


routes = [Route("/token", token, methods=["POST"])]
