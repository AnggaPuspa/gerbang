"""RFC 7009 token revocation."""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from gateway.oauth import store
from gateway.oauth.token import NO_STORE, authenticate_client, error
from gateway.security import BodyTooLarge, client_ip, read_form


async def revoke(request: Request) -> Response:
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
    h = store.hash_token(form.get("token", ""))
    refresh = s.db.one("SELECT family_id, client_id FROM refresh_tokens WHERE token_hash=?", (h,))
    if refresh is not None and refresh["client_id"] == client.client_id:
        store.revoke_family(s.db, refresh["family_id"])
    else:
        s.db.execute("UPDATE access_tokens SET revoked=1 WHERE token_hash=? AND client_id=?",
                     (h, client.client_id))
    return JSONResponse({}, headers=NO_STORE)


routes = [Route("/revoke", revoke, methods=["POST"])]
