from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from gateway.config import DEFAULT_INSTRUCTIONS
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


async def test_challenge_identical_for_every_failure(gw: Any, clock: Any) -> None:
    app, c = gw
    add_token(app, "wrong-aud", resource="https://other.example/mcp")
    add_token(app, "expired", expires_in=-1000)
    add_token(app, "revoked")
    app.state.db.execute("UPDATE access_tokens SET revoked=1 WHERE family_id='fam-revoked'")
    r0 = await c.post("/mcp", json=INIT)
    assert r0.status_code == 401
    assert r0.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource", scope="mcp"')
    bodies = set()
    for tok in ("garbage", "wrong-aud", "expired", "revoked"):
        r = await post(c, tok, INIT)
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith('Bearer error="invalid_token", resource_metadata=')
        bodies.add(r.content)
    assert len(bodies) == 1 and r0.content == bodies.pop()


async def test_static_key_full_policy_sees_everything(gw: Any, mock: Any) -> None:
    _, c = gw
    names = [t["name"] for t in (await post(c, STATIC_KEY, LIST)).json()["result"]["tools"]]
    assert "delete_bank" in names and "clear_memories" in names
    r = await post(c, STATIC_KEY, call("delete_bank", {"bank_id": "x"}))
    assert "result" in r.json() and mock.tool_calls() == ["delete_bank"]
    r = await post(c, STATIC_KEY, call("retain", {"content": "x"}))  # no bank rules for full policy
    assert "result" in r.json()


async def test_static_allowlist_policy(make_gateway: Any, mock: Any) -> None:
    _, c = await make_gateway(STATIC_KEY_TOOL_POLICY="allowlist")
    names = [t["name"] for t in (await post(c, STATIC_KEY, LIST)).json()["result"]["tools"]]
    assert names == ["list_banks", "recall", "reflect", "retain"]
    assert "error" in (await post(c, STATIC_KEY, call("delete_bank", {}))).json()


async def test_oauth_sees_only_allowlisted_tools(gw: Any) -> None:
    app, c = gw
    names = [t["name"] for t in (await post(c, oauth(app), LIST)).json()["result"]["tools"]]
    assert names == ["list_banks", "recall", "reflect", "retain"]


async def test_destructive_calls_never_reach_upstream(gw: Any, mock: Any) -> None:
    app, c = gw
    tok = oauth(app)
    for name in ("delete_bank", "clear_memories", "sync_retain", "RESET_all", "nonexistent"):
        r = await post(c, tok, call(name, {"bank_id": "personal"}, mid=9))
        assert r.status_code == 200
        assert r.json() == {"jsonrpc": "2.0", "id": 9, "error": {"code": -32602, "message": "Unknown tool"}}
    assert (await post(c, tok, {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "delete_bank"}})
            ).status_code == 202
    bad = await post(c, tok, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": "x"})
    assert bad.json()["error"]["code"] == -32602
    assert mock.calls == [] and mock.tool_calls() == []


async def test_batch_with_blocked_item_rejected_whole(gw: Any, mock: Any) -> None:
    app, c = gw
    batch = [call("recall", {"query": "q"}, mid=1), call("delete_bank", {}, mid=2),
             {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    tok = oauth(app)
    r = await post(c, tok, batch)
    body = r.json()
    assert r.status_code == 200 and [e["id"] for e in body] == [1, 2] and all("error" in e for e in body)
    assert mock.calls == []
    ok = await post(c, tok, [call("recall", {"query": "q"}, mid=1), call("list_banks", mid=2)])
    assert [e["id"] for e in ok.json()] == [1, 2] and mock.tool_calls() == ["recall", "list_banks"]


async def test_unknown_methods_blocked_for_oauth(gw: Any, mock: Any) -> None:
    app, c = gw
    tok = oauth(app)
    for method in ("sampling/createMessage", "roots/list", "admin/anything", "tools/../x",
                   "resources/list", "resources/read", "prompts/list", "prompts/get", "completion/complete"):
        r = await post(c, tok, {"jsonrpc": "2.0", "id": 5, "method": method})
        assert r.json()["error"]["code"] == -32601
    assert mock.calls == []
    for method in ("ping", "notifications/initialized", "logging/setLevel"):
        r = await post(c, tok, {"jsonrpc": "2.0", "id": 5, "method": method})
        assert r.status_code in (200, 202) and "error" not in r.text
    assert len(mock.calls) == 3


async def test_instructions_injection_json_and_modes(gw: Any, mock: Any, make_gateway: Any) -> None:
    app, c = gw
    for token in (oauth(app), STATIC_KEY):
        text = (await post(c, token, INIT)).json()["result"]["instructions"]
        assert text == DEFAULT_INSTRUCTIONS and len(text) <= 512
    mock.instructions = None  # field missing
    assert (await post(c, STATIC_KEY, INIT)).json()["result"]["instructions"] == DEFAULT_INSTRUCTIONS
    mock.instructions = "upstream text"
    assert (await post(c, STATIC_KEY, INIT)).json()["result"]["instructions"] == "upstream text"
    _, c2 = await make_gateway(MCP_INSTRUCTIONS_MODE="override", MCP_INSTRUCTIONS="Custom text.")
    assert (await post(c2, STATIC_KEY, INIT)).json()["result"]["instructions"] == "Custom text."


def test_default_instructions_generic() -> None:
    forbidden = ("hindsight", "moodle", "drive", "telegram")  # generic check list
    assert len(DEFAULT_INSTRUCTIONS) <= 512
    assert not any(word in DEFAULT_INSTRUCTIONS.lower() for word in forbidden)


async def test_sse_rewrite_and_filter(gw: Any, mock: Any) -> None:
    app, c = gw
    mock.sse = True
    r = await post(c, oauth(app), [INIT, LIST])
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers.get("x-accel-buffering") == "no"
    raw = r.content
    assert raw.startswith(b"id: 1\r\nevent: message\r\ndata: ")  # untouched event is byte-identical
    datas = [json.loads(line[6:]) for line in raw.split(b"\n") if line.startswith(b"data: ")]
    assert datas[1]["result"]["instructions"] == DEFAULT_INSTRUCTIONS
    assert [t["name"] for t in datas[2]["result"]["tools"]] == ["list_banks", "recall", "reflect", "retain"]


async def test_sse_events_arrive_incrementally(gw: Any, mock: Any) -> None:
    _, c = gw
    mock.sse = True
    mock.hold_after_first = True
    async with c.stream("POST", "/mcp", json=INIT, headers=bearer(STATIC_KEY)) as r:
        it = r.aiter_raw()
        first = await asyncio.wait_for(it.__anext__(), 5)
        assert b"notifications/message" in first
        assert not mock.finished.is_set()  # delivered before the upstream finished
        mock.gate.set()
        rest = b"".join([chunk async for chunk in it])
    assert mock.finished.is_set() and DEFAULT_INSTRUCTIONS.encode() in rest


async def test_non_rewritten_stream_passthrough_is_incremental(gw: Any, mock: Any) -> None:
    _, c = gw
    mock.sse = True
    mock.hold_after_first = True
    async with c.stream("POST", "/mcp", json=call("recall", {"query": "q"}), headers=bearer(STATIC_KEY)) as r:
        it = r.aiter_raw()
        assert b"working" in await asyncio.wait_for(it.__anext__(), 5)
        assert not mock.finished.is_set()
        mock.gate.set()
        async for _ in it:
            pass


async def test_three_bank_tools_with_credential_swap(gw: Any, mock: Any) -> None:
    app, c = gw
    tok = oauth(app)
    for bank in ("personal", "project-a", "project-b"):
        r = await post(c, tok, call("retain", {"content": "c", "bank_id": bank}), **{"X-Bank-Id": "evil"})
        assert "result" in r.json()
    await post(c, tok, call("recall", {"query": "q", "bank_id": "personal"}))
    await post(c, tok, call("list_banks", {}))
    assert mock.tool_calls() == ["retain"] * 3 + ["recall", "list_banks"]
    for rec in mock.calls:
        assert rec["headers"]["authorization"] == f"Bearer {UPSTREAM_KEY}"
        assert "x-bank-id" not in rec["headers"] and tok not in json.dumps(rec["headers"])
        assert rec["path"] == "/mcp/"


async def test_write_bank_rules(make_gateway: Any, mock: Any) -> None:
    app, c = await make_gateway(WRITE_BANK_DENYLIST="Blocked")
    tok = oauth(app)
    bad: list[Any] = [None, "", "  ", 5, ["a"], "bad bank!", "blocked", "../x"]
    for value in bad:
        args: dict[str, Any] = {"content": "c"} if value is None else {"content": "c", "bank_id": value}
        r = await post(c, tok, call("retain", args))
        assert r.json()["error"]["code"] == -32602, value
    assert (await post(c, tok, call("retain", {"content": "c"}))).json()["error"]["message"].startswith(
        "bank_id is required")
    assert (await post(c, tok, call("retain", None))).json()["error"]["code"] == -32602
    assert mock.calls == []
    app2, c2 = await make_gateway(WRITE_BANK_ALLOWLIST="personal")
    t2 = add_token(app2, "t2")
    assert "error" in (await post(c2, t2, call("retain", {"bank_id": "other"}))).json()
    assert "error" in (await post(c2, t2, call("retain", {"bank_id": "Personal"}))).json()  # case-sensitive
    assert "result" in (await post(c2, t2, call("retain", {"bank_id": "personal"}))).json()
