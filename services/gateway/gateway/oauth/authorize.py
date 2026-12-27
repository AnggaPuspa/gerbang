"""Authorization endpoint: validation, owner login, consent, code issuance."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from gateway.hashpw import verify_password
from gateway.oauth import pages, pkce, store
from gateway.oauth.logo import logo_key
from gateway.oauth.clients import Client, resolve_client
from gateway.oauth.redirects import redirect_allowed
from gateway.security import BodyTooLarge, client_ip, csrf_ok, read_form
from gateway.sessions import (
    Session, create_session, drop_session, global_delay, load_session, locked_seconds,
    record_failure, record_success, sessions_full, set_cookie,
)

FIELDS = ("client_id", "redirect_uri", "response_type", "code_challenge", "code_challenge_method",
          "state", "resource", "scope")
LOGIN_ERROR = "Kata sandi salah atau terlalu banyak percobaan. Coba lagi nanti."


@dataclass(frozen=True)
class AuthRequest:
    client: Client
    redirect_uri: str
    state: str
    code_challenge: str
    resource: str
    scope: str
    fields: dict[str, str]


def _redirect(base: str, params: dict[str, str]) -> RedirectResponse:
    parts = urlsplit(base)
    query = parse_qsl(parts.query, keep_blank_values=True) + [(k, v) for k, v in params.items() if v != ""]
    return RedirectResponse(urlunsplit(parts._replace(query=urlencode(query))), status_code=303)


def _oauth_error(req: AuthRequest, issuer: str, error: str, description: str) -> RedirectResponse:
    return _redirect(req.redirect_uri, {"error": error, "error_description": description,
                                        "state": req.state, "iss": issuer})


async def parse_request(request: Request, params: dict[str, str]) -> AuthRequest | Response:
    """Validate client and redirect_uri first (HTML error, never a redirect), then the rest."""
    settings = request.app.state.settings
    fields = {k: params.get(k, "") for k in FIELDS}
    client = await resolve_client(request, fields["client_id"])
    uri = fields["redirect_uri"]
    if client is None:
        return pages.error_page("Klien tidak dikenal.")
    if uri not in client.redirect_uris or not redirect_allowed(settings, uri):
        return pages.error_page("redirect_uri tidak cocok dengan klien.")
    resource = fields["resource"] or settings.resource
    scope = fields["scope"] or " ".join(settings.scopes)
    req = AuthRequest(client, uri, fields["state"][:512], fields["code_challenge"], resource, scope, fields)
    issuer = settings.issuer
    if fields["response_type"] != "code":
        return _oauth_error(req, issuer, "unsupported_response_type", "response_type must be code")
    if fields["code_challenge_method"] != "S256" or not pkce.valid_challenge(fields["code_challenge"]):
        return _oauth_error(req, issuer, "invalid_request", "PKCE with S256 is required")
    if resource != settings.resource:
        return _oauth_error(req, issuer, "invalid_target", "unknown resource")
    if not set(scope.split()) <= set(settings.scopes):
        return _oauth_error(req, issuer, "invalid_scope", "unsupported scope")
    return req


async def _consent(request: Request, req: AuthRequest, session: Session) -> Response:
    key = await logo_key(request.app.state, req.client.logo_uri)
    return pages.consent_page(req.fields, session.csrf, req.client.name, req.client.origin,
                              req.redirect_uri, req.resource, req.scope, req.client.details,
                              kind=req.client.kind, logo_url=f"/client-logo/{key}" if key else None,
                              verified_host=req.client.origin if req.client.kind == "cimd" else None)


async def authorize_get(request: Request) -> Response:
    state = request.app.state
    if not state.authorize_limiter.allow(client_ip(request, state.settings.trust_proxy)):
        return pages.error_page("Terlalu banyak permintaan.", 429)
    req = await parse_request(request, dict(request.query_params))
    if isinstance(req, Response):
        return req
    session = load_session(request, state.settings, state.db, state.clock())
    if session is not None and session.authed:
        return await _consent(request, req, session)
    if session is None and sessions_full(state.db, state.clock()):
        return pages.error_page("Server sibuk. Coba lagi nanti.", 503)
    fresh = session or create_session(state.db, state.clock(), state.settings.session_ttl)
    response = pages.login_page(req.fields, fresh.csrf)
    if session is None:
        set_cookie(response, state.settings, fresh)
    return response


async def _login(request: Request, req: AuthRequest, form: dict[str, str], session: Session) -> Response:
    state = request.app.state
    ip = client_ip(request, state.settings.trust_proxy)
    now = state.clock()
    locked = locked_seconds(state.db, ip, now) > 0
    delay = global_delay(state.db, now)
    if delay:
        await asyncio.sleep(delay)
    password = form.get("password", "")[:256]
    # Always run a scrypt verification so locked and unlocked paths take similar time.
    ok = await asyncio.to_thread(verify_password, password if not locked else "", state.settings.owner_password_hash)
    if locked or not ok:
        if not locked:
            record_failure(state.db, ip, now)
        state.log.warning("owner login rejected")
        return pages.login_page(req.fields, session.csrf, LOGIN_ERROR, 429 if locked else 401)
    record_success(state.db, ip)
    drop_session(state.db, session.sid)
    fresh = create_session(state.db, now, state.settings.session_ttl, authed=True)
    response = await _consent(request, req, fresh)
    set_cookie(response, state.settings, fresh)
    return response


async def authorize_post(request: Request) -> Response:
    state = request.app.state
    settings = state.settings
    if not state.authorize_limiter.allow(client_ip(request, settings.trust_proxy)):
        return pages.error_page("Terlalu banyak permintaan.", 429)
    try:
        form = await read_form(request)
    except BodyTooLarge:
        return pages.error_page("Permintaan terlalu besar.", 413)
    session = load_session(request, settings, state.db, state.clock())
    if session is None or not csrf_ok(session.csrf, form.get("csrf", "")):
        return pages.error_page("Sesi berakhir. Mulai ulang dari aplikasi.")
    req = await parse_request(request, form)
    if isinstance(req, Response):
        return req
    action = form.get("action")
    if action == "login":
        return await _login(request, req, form, session)
    if not session.authed:
        return pages.login_page(req.fields, session.csrf)
    if action == "approve":
        code = store.create_code(
            state.db, client_id=req.client.client_id, redirect_uri=req.redirect_uri,
            code_challenge=req.code_challenge, resource=req.resource, scope=req.scope,
            now=state.clock(), ttl=settings.auth_code_ttl,
        )
        return _redirect(req.redirect_uri, {"code": code, "state": req.state, "iss": settings.issuer})
    return _oauth_error(req, settings.issuer, "access_denied", "The owner denied the request")


routes = [
    Route("/authorize", authorize_get, methods=["GET"]),
    Route("/authorize", authorize_post, methods=["POST"]),
]
