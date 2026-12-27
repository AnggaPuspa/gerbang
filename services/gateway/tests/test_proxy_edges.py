from __future__ import annotations

import io
from typing import Any

import httpx

from tests.conftest import BASE, STATIC_KEY, UPSTREAM_KEY, add_token

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def call(name: str, arguments: dict[str, Any] | None = None, mid: int = 3) -> dict[str, Any]:
    params: dict[str, Any] = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return {"jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": params}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def post(c: httpx.AsyncClient, token: str, payload: Any, **headers: str) -> httpx.Response:
    return await c.post("/mcp", json=payload, headers={**bearer(token), **headers})


def oauth(app: Any, name: str = "tok-oauth-1") -> str:
    return add_token(app, name)


async def test_path_banks_not_reachable(gw: Any, mock: Any) -> None:
    _, c = gw
    for path in ("/mcp/some-bank", "/mcp/some-bank/", "/mcp/kb/x/"):
        assert (await c.post(path, json=INIT, headers=bearer(STATIC_KEY))).status_code == 404
    assert (await c.post("/mcp/", json=INIT, headers=bearer(STATIC_KEY))).status_code == 200
    assert mock.calls[-1]["path"] == "/mcp/" and len(mock.calls) == 1


async def test_origin_and_host_validation(gw: Any, mock: Any) -> None:
    _, c = gw
    h = bearer(STATIC_KEY)
    assert (await c.post("/mcp", json=INIT, headers={**h, "Origin": "https://evil.example"})).status_code == 403
    assert (await c.post("/mcp", json=INIT, headers={**h, "Origin": "null"})).status_code == 403
    for origin in ("https://chatgpt.com", BASE):
        assert (await c.post("/mcp", json=INIT, headers={**h, "Origin": origin})).status_code == 200
    assert (await c.post("/mcp", json=INIT, headers={**h, "Host": "evil.example"})).status_code == 403
    assert (await c.post("/mcp", json=INIT, headers={**h, "Host": "localhost:8000"})).status_code == 200
    # origin is checked before authentication
    r = await c.post("/mcp", json=INIT, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert len(mock.calls) == 3


async def test_body_limit_and_parse_errors(make_gateway: Any, mock: Any) -> None:
    _, c = await make_gateway(MAX_REQUEST_BODY_BYTES="1024")
    r = await c.post("/mcp", content=b"x" * 5000, headers=bearer(STATIC_KEY))
    assert r.status_code == 413
    async def chunks() -> Any:
        for _ in range(5):
            yield b"y" * 500
    assert (await c.post("/mcp", content=chunks(), headers=bearer(STATIC_KEY))).status_code == 413
    bad = await c.post("/mcp", content=b"{nope", headers=bearer(STATIC_KEY))
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
    assert (await c.post("/mcp", json=[], headers=bearer(STATIC_KEY))).status_code == 400
    assert mock.calls == []


async def test_header_hygiene(gw: Any, mock: Any) -> None:
    _, c = gw
    r = await post(c, STATIC_KEY, INIT, **{"Cookie": "sid=1", "X-Forwarded-For": "192.0.2.4",
                                           "Mcp-Session-Id": "abc", "MCP-Protocol-Version": "2025-06-18"})
    sent = mock.calls[0]["headers"]
    for name in ("cookie", "x-forwarded-for", "origin", "x-bank-id"):
        assert name not in sent
    assert sent["mcp-session-id"] == "abc" and sent["mcp-protocol-version"] == "2025-06-18"
    assert r.headers["mcp-session-id"] == "sess-1"
    assert "set-cookie" not in r.headers and "x-leak" not in r.headers


async def test_upstream_auth_failures_map_to_502(gw: Any, mock: Any) -> None:
    _, c = gw
    mock.api_key = "something-else"
    for _ in range(2):
        r = await post(c, STATIC_KEY, INIT)
        assert r.status_code == 502 and r.json() == {"error": "upstream_error"}
        assert "www-authenticate" not in r.headers
    mock.api_key = UPSTREAM_KEY
    mock.status = 403
    assert (await post(c, STATIC_KEY, INIT)).status_code == 502


async def test_unreachable_upstream_is_502(gw: Any) -> None:
    app, c = gw

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    app.state.upstream = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    assert (await post(c, STATIC_KEY, INIT)).status_code == 502


async def test_logs_never_contain_secrets(gw: Any, mock: Any) -> None:
    app, c = gw
    stream = io.StringIO()
    handler = app.state.log.handlers[0]
    handler.setStream(stream)
    tok = oauth(app, "tok-secret-value-abcdef")
    await post(c, tok, call(UPSTREAM_KEY, {}))  # hostile tool name echoing a secret
    await post(c, tok, call("retain", {"content": "c"}))
    await post(c, "tok-garbage", INIT)
    mock.api_key = "different"
    await post(c, STATIC_KEY, INIT)
    out = stream.getvalue()
    assert "blocked message" in out and "upstream rejected" in out
    for secret in (UPSTREAM_KEY, STATIC_KEY, "tok-secret-value-abcdef", "tok-garbage"):
        assert secret not in out


async def test_get_and_delete_pass_through(gw: Any, mock: Any) -> None:
    _, c = gw
    r = await c.get("/mcp", headers={**bearer(STATIC_KEY), "Last-Event-ID": "5"})
    assert r.status_code == 202 and mock.calls[-1]["method"] == "GET"
    assert mock.calls[-1]["headers"]["last-event-id"] == "5"
    assert (await c.delete("/mcp", headers=bearer(STATIC_KEY))).status_code == 202
    assert (await c.get("/mcp")).status_code == 401
