from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from gateway.auth import challenge_response
from tests.conftest import (
    BASE, CHATGPT_REDIRECT, auth_params, exchange, get_code,
    VERIFIER, hidden, login_and_consent, register_client,
)


async def test_health(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["strict-transport-security"]
    assert r.headers["x-request-id"]


async def test_full_flow(client: httpx.AsyncClient, app: Any) -> None:
    reg = await register_client(client, grant_types=["authorization_code", "refresh_token"])
    cid = reg["client_id"]
    # wrong password is rejected, then the rate limit locks even the right one
    for _ in range(5):
        bad = await login_and_consent(client, auth_params(cid), password="nope")
        assert bad.status_code == 401
    locked = await login_and_consent(client, auth_params(cid))
    assert locked.status_code == 429
    app.state.db.execute("DELETE FROM login_attempts")
    code = await get_code(client, cid)
    r = await exchange(client, cid, code)
    assert r.status_code == 200, r.text
    tokens = r.json()
    assert r.headers["cache-control"] == "no-store" and tokens["token_type"] == "Bearer"
    # refresh rotation
    r2 = await client.post("/token", data={"grant_type": "refresh_token", "client_id": cid,
                                           "refresh_token": tokens["refresh_token"]})
    assert r2.status_code == 200
    new = r2.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    # reuse of the rotated token revokes the whole family
    reuse = await client.post("/token", data={"grant_type": "refresh_token", "client_id": cid,
                                              "refresh_token": tokens["refresh_token"]})
    assert reuse.status_code == 400 and reuse.json()["error"] == "invalid_grant"
    after = await client.post("/token", data={"grant_type": "refresh_token", "client_id": cid,
                                              "refresh_token": new["refresh_token"]})
    assert after.status_code == 400
    assert app.state.db.one("SELECT COUNT(*) n FROM access_tokens WHERE revoked=0")["n"] == 0


async def test_revoke(client: httpx.AsyncClient, app: Any) -> None:
    cid = (await register_client(client, grant_types=["authorization_code", "refresh_token"]))["client_id"]
    tokens = (await exchange(client, cid, await get_code(client, cid))).json()
    r = await client.post("/revoke", data={"client_id": cid, "token": tokens["refresh_token"]})
    assert r.status_code == 200
    assert app.state.db.one("SELECT COUNT(*) n FROM access_tokens WHERE revoked=0")["n"] == 0
    unknown = await client.post("/revoke", data={"client_id": cid, "token": "whatever"})
    assert unknown.status_code == 200


async def test_pkce_failures(client: httpx.AsyncClient) -> None:
    cid = (await register_client(client))["client_id"]
    wrong = await exchange(client, cid, await get_code(client, cid), code_verifier="w" * 50)
    assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_grant"
    missing = await exchange(client, cid, await get_code(client, cid), code_verifier=None)
    assert missing.status_code == 400
    for params in ({"code_challenge_method": "plain"}, {"code_challenge_method": None}, {"code_challenge": None}):
        r = await client.get("/authorize", params=auth_params(cid, **params))
        assert r.status_code == 303
        query = parse_qs(urlsplit(r.headers["location"]).query)
        assert query["error"] == ["invalid_request"] and query["iss"] == [BASE] and query["state"] == ["st-1"]


async def test_redirect_uri_mismatch_never_redirects(client: httpx.AsyncClient) -> None:
    cid = (await register_client(client))["client_id"]
    r = await client.get("/authorize", params=auth_params(cid, redirect_uri="https://chatgpt.com/connector/oauth/zzz"))
    assert r.status_code == 400 and "location" not in r.headers
    unknown = await client.get("/authorize", params=auth_params("nope"))
    assert unknown.status_code == 400
    code = await get_code(client, cid)
    bad = await exchange(client, cid, code, redirect_uri="https://chatgpt.com/connector/oauth/zzz")
    assert bad.status_code == 400


async def test_code_reuse_revokes_tokens(client: httpx.AsyncClient, app: Any) -> None:
    cid = (await register_client(client))["client_id"]
    code = await get_code(client, cid)
    assert (await exchange(client, cid, code)).status_code == 200
    again = await exchange(client, cid, code)
    assert again.status_code == 400
    assert app.state.db.one("SELECT COUNT(*) n FROM access_tokens WHERE revoked=0")["n"] == 0


async def test_expired_code(client: httpx.AsyncClient, clock: Any) -> None:
    cid = (await register_client(client))["client_id"]
    code = await get_code(client, cid)
    clock.now += 61
    assert (await exchange(client, cid, code)).status_code == 400


async def test_resource_checks(client: httpx.AsyncClient) -> None:
    cid = (await register_client(client))["client_id"]
    r = await client.get("/authorize", params=auth_params(cid, resource="https://other.example/mcp"))
    assert r.status_code == 303 and "invalid_target" in r.headers["location"]
    code = await get_code(client, cid)
    mismatch = await exchange(client, cid, code, resource="https://other.example/mcp")
    assert mismatch.status_code == 400 and mismatch.json()["error"] == "invalid_target"
    # resource omitted defaults to the canonical resource
    code2 = await get_code(client, cid, resource=None)
    assert (await exchange(client, cid, code2, resource=None)).status_code == 200


async def test_deny_and_csrf(client: httpx.AsyncClient) -> None:
    cid = (await register_client(client))["client_id"]
    consent = await login_and_consent(client, auth_params(cid))
    form = hidden(consent.text)
    forged = await client.post("/authorize", data={**form, "action": "approve", "csrf": "bad"})
    assert forged.status_code == 400
    denied = await client.post("/authorize", data={**form, "action": "deny"})
    assert denied.status_code == 303 and "access_denied" in denied.headers["location"]
    assert "iss=" in denied.headers["location"]
    assert "form-action 'self' https://chatgpt.com" in consent.headers["content-security-policy"]


async def test_audience_and_expiry(client: httpx.AsyncClient, app: Any, clock: Any) -> None:
    from gateway.auth import resolve_principal
    from starlette.requests import Request

    cid = (await register_client(client))["client_id"]
    token = (await exchange(client, cid, await get_code(client, cid))).json()["access_token"]

    def principal(tok: str) -> Any:
        scope = {"type": "http", "headers": [(b"authorization", f"Bearer {tok}".encode())], "app": app}
        return resolve_principal(Request(scope))

    assert principal(token).kind == "oauth"
    assert principal("static-key-0123456789abcdefghij").kind == "static"
    assert principal("garbage") is None
    app.state.db.execute("UPDATE access_tokens SET resource='https://other.example/mcp'")
    assert principal(token) is None
    app.state.db.execute("UPDATE access_tokens SET resource=?", (f"{BASE}/mcp",))
    clock.now += 3600 + 31
    assert principal(token) is None


def test_challenge_header(settings: Any) -> None:
    anon = challenge_response(settings, False).headers["www-authenticate"]
    assert anon == (f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource", scope="mcp"')
    assert 'error="invalid_token"' in challenge_response(settings, True).headers["www-authenticate"]


async def test_register_validation(client: httpx.AsyncClient) -> None:
    for body in ({"redirect_uris": ["https://evil.example/cb"]}, {"redirect_uris": ["javascript:alert(1)"]},
                 {"redirect_uris": [CHATGPT_REDIRECT + "#x"]}, {"redirect_uris": [CHATGPT_REDIRECT],
                                                              "grant_types": ["password"]}):
        assert (await client.post("/register", json=body)).status_code == 400
    ok = await client.post("/register", json={"redirect_uris": ["http://127.0.0.1:8123/cb"]})
    assert ok.status_code == 201
    secret = await register_client(client, token_endpoint_auth_method="client_secret_post")
    assert secret["client_secret"]
    assert (await client.post("/register", content=b"x" * 9000)).status_code == 413


async def test_confidential_client_requires_secret(client: httpx.AsyncClient) -> None:
    reg = await register_client(client, token_endpoint_auth_method="client_secret_post")
    cid = reg["client_id"]
    code = await get_code(client, cid)
    assert (await exchange(client, cid, code)).status_code == 401
    code = await get_code(client, cid)
    assert (await exchange(client, cid, code, client_secret=reg["client_secret"])).status_code == 200
