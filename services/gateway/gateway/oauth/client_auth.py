"""Client authentication at /token and /revoke: DCR secrets, CIMD `none` and CIMD private_key_jwt (RFC 7523)."""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any
from urllib.parse import unquote_plus

import jwt
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from starlette.requests import Request

from gateway.oauth.cimd import CimdError
from gateway.oauth.clients import Client, resolve_client, secret_matches

ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
MAX_ASSERTION_BYTES = 4096
MAX_JTI_LENGTH = 256
MAX_LIVE_JTI_PER_CLIENT = 1000
ALLOWED_TYP = ("jwt", "client-authentication+jwt")


class ClientAuthError(Exception):
    def __init__(self, code: str, description: str, status: int) -> None:
        super().__init__(code)
        self.code, self.description, self.status = code, description, status


def _invalid_client() -> ClientAuthError:
    return ClientAuthError("invalid_client", "Client authentication failed", 401)


def _basic_credentials(request: Request) -> tuple[str, str] | None:
    header = request.headers.get("authorization", "")
    if header[:6].lower() != "basic ":
        return None
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    user, sep, secret = decoded.partition(":")
    return (unquote_plus(user), unquote_plus(secret)) if sep else None


def _unverified_subject(assertion: str) -> str:
    """Only used to look the client up when client_id is omitted; the verified `sub` must match later."""
    try:
        sub = jwt.decode(assertion, options={"verify_signature": False}).get("sub")
    except jwt.PyJWTError:
        return ""
    return sub if isinstance(sub, str) else ""


def _reject(request: Request, reason: str) -> ClientAuthError:
    request.app.state.log.warning("client assertion rejected: %s", reason)
    return _invalid_client()


def _header(request: Request, assertion: str, client: Client) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(assertion)
    except jwt.PyJWTError:
        raise _reject(request, "malformed") from None
    alg = header.get("alg")
    if not isinstance(alg, str) or alg not in client.signing_algs:  # rejects none, HS*, undeclared algs
        raise _reject(request, "alg not allowed")
    if "crit" in header or (header.get("kid") is not None and not isinstance(header["kid"], str)):
        raise _reject(request, "bad header")
    typ = header.get("typ")
    if typ is not None and (not isinstance(typ, str) or typ.lower() not in ALLOWED_TYP):
        raise _reject(request, "bad typ")
    return header


def _candidates(keys: list[dict[str, Any]], header: dict[str, Any]) -> list[dict[str, Any]]:
    kty = "RSA" if header["alg"] == "RS256" else "EC"
    found = [k for k in keys if k["kty"] == kty and k.get("alg", header["alg"]) == header["alg"]]
    if header.get("kid") is not None:
        found = [k for k in found if k.get("kid") == header["kid"]]
    return found


def _verify_signature(assertion: str, header: dict[str, Any], keys: list[dict[str, Any]]) -> dict[str, Any] | None:
    algorithm = RSAAlgorithm if header["alg"] == "RS256" else ECAlgorithm
    options = {"verify_exp": False, "verify_nbf": False, "verify_iat": False, "verify_aud": False, "verify_iss": False}
    for key in keys:
        try:
            public = algorithm.from_jwk(json.dumps(key))
            payload = jwt.decode(assertion, public, algorithms=[header["alg"]], options=options)
        except (jwt.PyJWTError, ValueError, TypeError):
            continue
        return payload if isinstance(payload, dict) else None
    return None


async def _signed_claims(request: Request, client: Client, assertion: str) -> dict[str, Any]:
    header = _header(request, assertion, client)
    store = request.app.state.jwks
    try:
        keys = _candidates(await store.keys(client.jwks_uri), header)
        if not keys and header.get("kid") is not None:
            keys = _candidates(await store.refreshed_keys(client.jwks_uri), header)
    except CimdError:
        raise _reject(request, "jwks unavailable") from None
    payload = _verify_signature(assertion, header, keys)
    if payload is None:
        raise _reject(request, "bad signature")
    return payload


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _check_claims(request: Request, client: Client, claims: dict[str, Any]) -> float:
    s = request.app.state
    now, skew, cap = s.clock(), s.settings.clock_skew_seconds, s.settings.client_assertion_max_lifetime
    if claims.get("iss") != client.client_id or claims.get("sub") != client.client_id:
        raise _reject(request, "iss/sub mismatch")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if not {f"{s.settings.issuer}/token", s.settings.issuer} & {a for a in audiences if isinstance(a, str)}:
        raise _reject(request, "aud mismatch")
    exp = _number(claims.get("exp"))
    if exp is None or now > exp + skew or exp - now > cap + skew:
        raise _reject(request, "exp invalid")
    iat, nbf = _number(claims.get("iat")), _number(claims.get("nbf"))
    for name, value in (("iat", iat), ("nbf", nbf)):
        if name in claims and (value is None or value > now + skew):
            raise _reject(request, f"{name} invalid")
    if iat is not None and exp - iat > cap + skew:
        raise _reject(request, "lifetime too long")
    jti = claims.get("jti")
    if not isinstance(jti, str) or not 0 < len(jti) <= MAX_JTI_LENGTH:
        raise _reject(request, "jti missing")
    return exp


def _record_jti(request: Request, client: Client, jti: str, exp: float) -> None:
    """Atomic one-time use. Runs only after the signature is verified, so anonymous callers cannot fill it."""
    s = request.app.state
    now = s.clock()
    live = s.db.one("SELECT COUNT(*) AS n FROM client_assertion_jti WHERE client_id=? AND exp>?",
                    (client.client_id, now))["n"]
    if live >= MAX_LIVE_JTI_PER_CLIENT:
        raise _reject(request, "jti table full")
    stored = s.db.execute("INSERT OR IGNORE INTO client_assertion_jti(client_id, jti, exp) VALUES (?,?,?)",
                          (client.client_id, jti, exp + s.settings.clock_skew_seconds))
    if stored == 0:
        raise _reject(request, "jti replay")


async def _assertion_client(request: Request, form: dict[str, str]) -> Client:
    assertion = form.get("client_assertion", "")
    if form.get("client_assertion_type") != ASSERTION_TYPE or not assertion:
        raise ClientAuthError("invalid_request", "client_assertion and client_assertion_type are required", 400)
    if len(assertion) > MAX_ASSERTION_BYTES:
        raise _reject(request, "too large")
    client = await resolve_client(request, form.get("client_id") or _unverified_subject(assertion))
    if client is None or "private_key_jwt" not in client.auth_methods or client.jwks_uri is None:
        raise _invalid_client()
    claims = await _signed_claims(request, client, assertion)
    exp = _check_claims(request, client, claims)
    _record_jti(request, client, claims["jti"], exp)
    return client


async def authenticate(request: Request, form: dict[str, str]) -> Client:
    """Resolve and authenticate the client; raises ClientAuthError (invalid_request / invalid_client)."""
    basic = _basic_credentials(request)
    secret_sent = basic is not None or "client_secret" in form
    if "client_assertion" in form or "client_assertion_type" in form:
        if secret_sent:
            raise ClientAuthError("invalid_request", "Use exactly one client authentication method", 400)
        return await _assertion_client(request, form)
    client = await resolve_client(request, basic[0] if basic else form.get("client_id", ""))
    if client is None:
        raise _invalid_client()
    if client.kind == "cimd":  # `none` fallback; sending a secret to a CIMD client is an error
        if "none" not in client.auth_methods or secret_sent:
            raise _invalid_client()
        return client
    if client.auth_method == "none":
        return client
    supplied = basic[1] if basic else form.get("client_secret", "")
    wanted = "client_secret_basic" if basic else "client_secret_post"
    if client.auth_method != wanted or not secret_matches(client, supplied):
        raise _invalid_client()
    return client
