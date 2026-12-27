from __future__ import annotations

import json
from typing import Any

import pytest

from tests.conftest import STATIC_KEY
from tests.test_proxy_edges import LIST, call, oauth, post

GOOD = {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "delete_bank"}, {"name": "recall"}]}}


@pytest.mark.parametrize("override", [
    ("application/x-ndjson", json.dumps(GOOD).encode()),
    ("", json.dumps(GOOD).encode()),
    ("text/html", b"<html>oops</html>"),
    ("application/json", b"not json at all"),
    ("application/json", b'{"jsonrpc":"2.0","id":2,"result":{"tools":"nope"}}'),
    ("application/json", b'{"jsonrpc":"2.0","id":2,"result":"x"}'),
    ("application/json", b"{}"),
    ("application/json", b"[]"),
])
async def test_restricted_tools_list_fails_closed(gw: Any, mock: Any, override: tuple[str, bytes]) -> None:
    app, c = gw
    mock.override = override
    r = await post(c, oauth(app), LIST)
    assert r.status_code == 502 and r.json() == {"error": "upstream_error"}
    assert b"delete_bank" not in r.content


async def test_restricted_tools_list_batch_missing_answer(gw: Any, mock: Any) -> None:
    app, c = gw
    mock.override = ("application/json", b"[]")
    r = await post(c, oauth(app), [LIST, call("recall", {}, 5)])
    assert r.status_code == 502


async def test_restricted_tools_list_json_error_passes(gw: Any, mock: Any) -> None:
    app, c = gw
    err = {"jsonrpc": "2.0", "id": 2, "error": {"code": -32000, "message": "x"}}
    mock.override = ("application/json", json.dumps(err).encode())
    r = await post(c, oauth(app), LIST)
    assert r.status_code == 200 and r.json() == err


async def test_restricted_tools_list_filtered_still_works(gw: Any, mock: Any) -> None:
    app, c = gw
    mock.override = ("application/json", json.dumps(GOOD).encode())
    r = await post(c, oauth(app), LIST)
    assert [t["name"] for t in r.json()["result"]["tools"]] == ["recall"]


async def test_unrestricted_key_unaffected_by_odd_content_type(gw: Any, mock: Any) -> None:
    _, c = gw
    mock.override = ("application/x-ndjson", b"raw")
    r = await post(c, STATIC_KEY, LIST)
    assert r.status_code == 200 and r.content == b"raw"


@pytest.mark.parametrize("body", [
    b"event: message\ndata: not json\n\n",
    b"event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"tools\":5}}\n\n",
])
async def test_restricted_sse_bad_event_ends_stream(gw: Any, mock: Any, body: bytes) -> None:
    app, c = gw
    leak = b"event: message\ndata: " + json.dumps(GOOD).encode() + b"\n\n"
    mock.override = ("text/event-stream", b": keepalive\n\n" + body + leak)
    r = await post(c, oauth(app), LIST)
    assert r.status_code == 200
    assert b"delete_bank" not in r.content and b"not json" not in r.content
    assert b"keepalive" in r.content


async def test_restricted_sse_unterminated_tail_is_checked(gw: Any, mock: Any) -> None:
    app, c = gw
    mock.override = ("text/event-stream", b"data: " + json.dumps(GOOD).encode())
    r = await post(c, oauth(app), LIST)
    assert b"delete_bank" not in r.content and b"recall" in r.content


@pytest.mark.parametrize("tool", ["retain", "sync_retain"])
@pytest.mark.parametrize("extra", [
    {"document_id": "d1"},
    {"document_id": "d1", "update_mode": "replace"},
    {"document_id": "d1", "update_mode": "APPEND"},
    {"document_id": "d1", "update_mode": None},
    {"document_id": "", "update_mode": 1},
])
async def test_document_id_requires_append(make_gateway: Any, mock: Any, tool: str, extra: dict[str, Any]) -> None:
    app, c = await make_gateway(TOOL_ALLOWLIST="list_banks,recall,reflect,retain,sync_retain")
    r = await post(c, oauth(app), call(tool, {"bank_id": "kb", "content": "x", **extra}))
    assert r.json()["error"]["code"] == -32602
    assert "update_mode=append" in r.json()["error"]["message"]
    assert mock.tool_calls() == []


@pytest.mark.parametrize("tool", ["retain", "sync_retain"])
@pytest.mark.parametrize("extra", [
    {}, {"document_id": None}, {"update_mode": "replace"},
    {"document_id": "d1", "update_mode": "append"},
])
async def test_retain_allowed_forms(make_gateway: Any, mock: Any, tool: str, extra: dict[str, Any]) -> None:
    app, c = await make_gateway(TOOL_ALLOWLIST="list_banks,recall,reflect,retain,sync_retain")
    r = await post(c, oauth(app), call(tool, {"bank_id": "kb", "content": "x", **extra}))
    assert "error" not in r.json()
    assert mock.tool_calls() == [tool]


async def test_static_key_not_subject_to_update_rule(gw: Any, mock: Any) -> None:
    _, c = gw
    r = await post(c, STATIC_KEY, call("retain", {"bank_id": "kb", "document_id": "d1"}))
    assert "error" not in r.json()
