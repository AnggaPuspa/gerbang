"""Example tests for the MCP client and tool wrapper (httpx.MockTransport, no network)."""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from app.agent.mcp_client import (
    McpAuthError,
    McpClient,
    McpError,
    McpTool,
    McpUnavailable,
)
from app.agent.tools import NAME_RE, Risk, ToolContext, validate_args
from app.agent.tools_mcp import McpToolProvider, classify_risk

URL = "http://drive.test/mcp"
TOKEN = "s3cr3t-token-xyz"


class FakeServer:
    """Scriptable MCP server behind httpx.MockTransport."""

    def __init__(self, *, session=True, sse=False, tools=None, pages=None):
        self.session = session
        self.sse = sse
        self.tools = tools or []
        self.pages = pages
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []
        self.live_sessions: set[str] = set()
        self.counter = 0
        self.fail_next: list = []  # exceptions or status ints, consumed per tools/* request
        self.call_result = {"content": [{"type": "text", "text": "ok"}]}
        self.always_404 = False

    def reply(self, rid, result=None, error=None, extra=None) -> httpx.Response:
        msg = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        headers = dict(extra or {})
        if self.sse:
            note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
            text = (
                ": keepalive\n\nid: 1\nretry: 100\n"
                f"data: {json.dumps(note)}\n\n"
                f"event: message\ndata: {json.dumps(msg)}\n\n"
                'data: {"jsonrpc":"2.0","id":999,"result":{}}\n\n'
            )
            headers["content-type"] = "text/event-stream"
            return httpx.Response(200, content=text.encode(), headers=headers)
        return httpx.Response(200, json=msg, headers=headers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "DELETE":
            sid = request.headers.get("mcp-session-id")
            self.live_sessions.discard(sid)
            return httpx.Response(405)
        body = json.loads(request.content)
        self.bodies.append(body)
        method = body.get("method")
        if method == "initialize":
            extra = {}
            if self.session:
                self.counter += 1
                sid = f"sess-{self.counter}"
                self.live_sessions.add(sid)
                extra["Mcp-Session-Id"] = sid
            return self.reply(
                body["id"], {"protocolVersion": "2025-03-26", "capabilities": {}}, extra=extra
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if self.session:
            sid = request.headers.get("mcp-session-id")
            if self.always_404 or sid not in self.live_sessions:
                return httpx.Response(404)
        if self.fail_next:
            item = self.fail_next.pop(0)
            if isinstance(item, Exception):
                raise item
            return httpx.Response(item)
        if method == "tools/list":
            if self.pages is not None:
                cursor = (body.get("params") or {}).get("cursor")
                idx = int(cursor) if cursor else 0
                res = {"tools": self.pages[idx]}
                if idx + 1 < len(self.pages):
                    res["nextCursor"] = str(idx + 1)
                return self.reply(body["id"], res)
            return self.reply(body["id"], {"tools": self.tools})
        if method == "tools/call":
            return self.reply(body["id"], self.call_result)
        return self.reply(body["id"], error={"code": -32601, "message": "x" * 500})

    def methods(self) -> list[str]:
        return [b.get("method") for b in self.bodies]


def make(server: FakeServer, **kw):
    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return McpClient(URL, kw.pop("token", TOKEN), http=http, **kw), http


def run(coro):
    return asyncio.run(coro)


async def _with(server, fn, **kw):
    client, http = make(server, **kw)
    try:
        return await fn(client)
    finally:
        await http.aclose()


def tool_dict(name, ro=None, desc="d", schema=None):
    d = {"name": name, "description": desc}
    if schema is not None:
        d["inputSchema"] = schema
    if ro is not None:
        d["annotations"] = {"readOnlyHint": ro}
    return d


# ------------------------------------------------------------------ client

def test_initialize_flow_and_headers():
    server = FakeServer(tools=[tool_dict("search_files", True, schema={"type": "object"})])

    async def go(c):
        return await c.list_tools()

    tools = run(_with(server, go))
    assert tools == [McpTool("search_files", "d", {"type": "object"}, True)]
    assert server.methods() == ["initialize", "notifications/initialized", "tools/list"]
    init = server.requests[0]
    assert init.headers["content-type"].startswith("application/json")
    assert init.headers["accept"] == "application/json, text/event-stream"
    assert init.headers["authorization"] == f"Bearer {TOKEN}"
    assert "mcp-session-id" not in init.headers
    p = server.bodies[0]["params"]
    assert p == {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "gerbang-bot", "version": "1"},
    }
    for req in server.requests[1:]:
        assert req.headers["mcp-session-id"] == "sess-1"
        assert req.headers["mcp-protocol-version"] == "2025-03-26"


def test_no_token_no_auth_header():
    server = FakeServer()

    async def go(c):
        await c.list_tools()

    run(_with(server, go, token=""))
    assert all("authorization" not in r.headers for r in server.requests)


def test_concurrent_calls_initialize_once():
    server = FakeServer()

    async def go(c):
        await asyncio.gather(*[c.call_tool("t", {}, retry_on_network=True) for _ in range(5)])

    run(_with(server, go))
    assert server.methods().count("initialize") == 1


def test_sse_reply_with_notification_before_response():
    server = FakeServer(sse=True, tools=[tool_dict("a")])

    async def go(c):
        tools = await c.list_tools()
        res = await c.call_tool("a", {"q": 1}, retry_on_network=True)
        return tools, res

    tools, res = run(_with(server, go))
    assert [t.name for t in tools] == ["a"]
    assert res.text == "ok" and res.is_error is False


def test_stateless_server_without_session_id():
    server = FakeServer(session=False, tools=[tool_dict("a")])

    async def go(c):
        await c.list_tools()
        assert c.session_id is None
        await c.aclose()

    run(_with(server, go))
    assert all("mcp-session-id" not in r.headers for r in server.requests)
    assert not any(r.method == "DELETE" for r in server.requests)


def test_404_recovery_exactly_one_reinitialize():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        server.live_sessions.clear()  # server forgot the session
        return await c.call_tool("t", {}, retry_on_network=False)

    res = run(_with(server, go))
    assert res.text == "ok"
    assert server.methods().count("initialize") == 2
    assert server.requests[-1].headers["mcp-session-id"] == "sess-2"


def test_second_404_fails():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        server.always_404 = True
        with pytest.raises(McpUnavailable):
            await c.call_tool("t", {}, retry_on_network=True)

    run(_with(server, go))
    assert server.methods().count("initialize") == 2
    assert server.methods().count("tools/call") == 2


def test_401_and_403_raise_auth_error_without_retry():
    for status in (401, 403):
        def handler(request, status=status):
            return httpx.Response(status)

        async def go():
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            try:
                with pytest.raises(McpAuthError) as ei:
                    await McpClient(URL, TOKEN, http=http).list_tools()
                assert TOKEN not in str(ei.value)
            finally:
                await http.aclose()

        run(go())


def test_other_http_error_is_unavailable():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        server.fail_next = [500]
        with pytest.raises(McpUnavailable):
            await c.call_tool("t", {}, retry_on_network=True)

    run(_with(server, go))


def test_oversized_json_reply():
    server = FakeServer(tools=[tool_dict("a", desc="x" * 5000)])

    async def go(c):
        with pytest.raises(McpUnavailable, match="reply too large"):
            await c.list_tools()

    run(_with(server, go, max_bytes=1000))


def test_oversized_sse_reply_stops_reading():
    big = "data: " + "x" * 5000 + "\n\n"

    def handler(request):
        body = json.loads(request.content)
        if body.get("method") == "initialize":
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}}
            )
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(
            200, content=big.encode(), headers={"content-type": "text/event-stream"}
        )

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(McpUnavailable, match="reply too large"):
                await McpClient(URL, "", http=http, max_bytes=1000).list_tools()
        finally:
            await http.aclose()

    run(go())


def test_pagination_follows_next_cursor():
    server = FakeServer(pages=[[tool_dict("a")], [tool_dict("b")], [tool_dict("c")]])

    async def go(c):
        return await c.list_tools()

    tools = run(_with(server, go))
    assert [t.name for t in tools] == ["a", "b", "c"]
    assert server.methods().count("tools/list") == 3


def test_list_tools_cap_200():
    server = FakeServer(pages=[[tool_dict(f"t{i}") for i in range(150)]] * 3)

    async def go(c):
        return await c.list_tools()

    assert len(run(_with(server, go))) == 200


def test_network_error_retries_for_read_only():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        server.fail_next = [httpx.ConnectError("boom")]
        return await c.call_tool("t", {}, retry_on_network=True)

    assert run(_with(server, go)).text == "ok"
    assert server.methods().count("initialize") == 2


def test_network_error_no_retry_for_destructive():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        server.fail_next = [httpx.ReadTimeout("slow")]
        with pytest.raises(McpUnavailable):
            await c.call_tool("t", {}, retry_on_network=False)

    run(_with(server, go))
    assert server.methods().count("tools/call") == 1  # one attempt, no retry
    assert server.methods().count("initialize") == 1


def test_network_error_twice_fails_for_read():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        server.fail_next = [httpx.ConnectError("a"), httpx.ConnectError("b")]
        with pytest.raises(McpUnavailable):
            await c.call_tool("t", {}, retry_on_network=True)

    run(_with(server, go))


def test_jsonrpc_error_message_cut():
    server = FakeServer()

    async def go(c):
        with pytest.raises(McpError) as ei:
            await c._call("bogus", {}, retry_on_network=True)
        assert len(str(ei.value)) == 200

    run(_with(server, go))


def test_call_tool_result_parsing():
    server = FakeServer()
    server.call_result = {
        "content": [
            {"type": "text", "text": "one"},
            {"type": "image", "data": "AAAA", "mimeType": "image/png"},
            {"type": "text", "text": "two"},
        ],
        "isError": True,
    }

    async def go(c):
        return await c.call_tool("t", {}, retry_on_network=True)

    res = run(_with(server, go))
    assert res.text == "one\n[konten non-teks dilewati]\ntwo"
    assert res.is_error is True


def test_aclose_sends_delete_with_session_and_ignores_405():
    server = FakeServer()

    async def go(c):
        await c.list_tools()
        await c.aclose()

    run(_with(server, go))
    dels = [r for r in server.requests if r.method == "DELETE"]
    assert len(dels) == 1 and dels[0].headers["mcp-session-id"] == "sess-1"


def test_aclose_swallows_network_failure():
    state = {"n": 0}

    def handler(request):
        if request.method == "DELETE":
            raise httpx.ConnectError("down")
        body = json.loads(request.content)
        if body.get("method") == "initialize":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": {}},
                headers={"Mcp-Session-Id": "s"},
            )
        if body.get("method") == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}})

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            c = McpClient(URL, "", http=http)
            await c.list_tools()
            await c.aclose()
        finally:
            await http.aclose()

    run(go())


def test_token_never_in_exceptions_logs_or_repr(caplog):
    caplog.set_level(logging.DEBUG)
    server = FakeServer()

    async def go(c):
        assert TOKEN not in repr(c) and TOKEN not in str(c)
        await c.list_tools()
        server.fail_next = [httpx.ConnectError(f"fail {URL}"), 500]
        with pytest.raises(McpUnavailable) as ei:
            await c.call_tool("secret_tool", {"q": "secret-arg"}, retry_on_network=True)
        assert TOKEN not in str(ei.value)
        server.fail_next = [401]
        with pytest.raises(McpAuthError) as ei2:
            await c.call_tool("secret_tool", {"q": "secret-arg"}, retry_on_network=True)
        assert TOKEN not in str(ei2.value)

    run(_with(server, go))
    text = caplog.text
    assert TOKEN not in text
    assert "secret-arg" not in text and "secret_tool" not in text


# ---------------------------------------------------------------- classify

@pytest.mark.parametrize(
    "name,ro,expected",
    [
        ("search_files", True, Risk.READ),
        ("list_folder", True, Risk.READ),
        ("search_files", None, Risk.DESTRUCTIVE),
        ("search_files", False, Risk.DESTRUCTIVE),
        ("delete_file", True, Risk.DESTRUCTIVE),
        ("Remove_Item", True, Risk.DESTRUCTIVE),
        ("overwrite", True, Risk.DESTRUCTIVE),
        ("move_file", True, Risk.DESTRUCTIVE),
        ("renameFile", True, Risk.DESTRUCTIVE),
        ("write_doc", True, Risk.DESTRUCTIVE),
        ("create_folder", True, Risk.DESTRUCTIVE),
        ("updateDoc", True, Risk.DESTRUCTIVE),
    ],
)
def test_classify_risk(name, ro, expected):
    assert classify_risk(name, ro) is expected


# ---------------------------------------------------------------- provider

def provider_for(server, ttl=300, clock=None):
    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    client = McpClient(URL, TOKEN, http=http)
    kw = {"clock": clock} if clock else {}
    return McpToolProvider(client, ttl_seconds=ttl, **kw), client, http


def test_tool_wrapping_and_handler():
    long_desc = "z" * 900
    server = FakeServer(
        tools=[
            tool_dict("Delete File!", True, "gone"),
            tool_dict("search-files", True, long_desc, {"type": "string", "properties": {"q": {"type": "string"}}}),
        ]
    )

    async def go():
        prov, client, http = provider_for(server)
        try:
            tools = await prov.tools()
            assert [t.name for t in tools] == ["mcp_search_files", "mcp_delete_file_"]
            read, destr = tools
            assert all(NAME_RE.match(t.name) for t in tools)
            assert read.risk is Risk.READ and destr.risk is Risk.DESTRUCTIVE
            assert read.group == "mcp" and read.status == "🗂 Cari file…"
            assert destr.status == "🗂 Siapkan aksi file…"
            assert read.description.startswith("File/Drive: ")
            assert len(read.description) == len("File/Drive: ") + 500
            assert read.schema["type"] == "object"
            assert destr.schema == {"type": "object", "properties": {"note": {"type": "string"}}}
            assert "<" not in destr.describe({"path": "/secret/value", "<b>": 1})
            summary = destr.describe({"path": "/secret/value"})
            assert summary == "Jalankan DeleteFile: path=/secret/value"
            long = destr.describe({"content": "x" * 500, "path": "a/b.md"})
            assert "content (500 karakter)" in long and "x" * 20 not in long
            ctx = ToolContext({}, None, 1, None)  # type: ignore[arg-type]
            assert await read.handler(ctx, {"q": "x"}) == "ok"
            server.call_result = {"content": [{"type": "text", "text": "bad"}], "isError": True}
            assert await read.handler(ctx, {}) == "Error: bad"
            cleaned, err = validate_args(read.schema, {"q": "x"})
            assert err is None and cleaned == {"q": "x"}
        finally:
            await http.aclose()

    run(go())


def test_retry_flag_follows_risk():
    seen = []
    server = FakeServer(tools=[tool_dict("find", True), tool_dict("push")])

    async def go():
        prov, client, http = provider_for(server)
        try:
            orig = client.call_tool

            async def spy(name, args, *, retry_on_network):
                seen.append((name, retry_on_network))
                return await orig(name, args, retry_on_network=retry_on_network)

            client.call_tool = spy  # type: ignore[method-assign]
            ctx = ToolContext({}, None, 1, None)  # type: ignore[arg-type]
            for t in await prov.tools():
                await t.handler(ctx, {})
        finally:
            await http.aclose()

    run(go())
    assert seen == [("find", True), ("push", False)]


def test_name_dedupe_and_sanitize():
    server = FakeServer(tools=[tool_dict("A.b"), tool_dict("a-b"), tool_dict("a b"), tool_dict("x" * 100)])

    async def go():
        prov, _, http = provider_for(server)
        try:
            return [t.name for t in await prov.tools()]
        finally:
            await http.aclose()

    names = run(go())
    assert names[:3] == ["mcp_a_b", "mcp_a_b_2", "mcp_a_b_3"]
    assert len(set(names)) == 4 and all(NAME_RE.match(n) for n in names)
    assert len(names[3]) == 64


def test_cap_30_read_first():
    tools = [tool_dict(f"w{i}") for i in range(25)] + [tool_dict(f"r{i}", True) for i in range(15)]
    server = FakeServer(tools=tools)

    async def go():
        prov, _, http = provider_for(server)
        try:
            return await prov.tools()
        finally:
            await http.aclose()

    out = run(go())
    assert len(out) == 30
    assert [t.risk for t in out[:15]] == [Risk.READ] * 15
    assert all(t.risk is Risk.DESTRUCTIVE for t in out[15:])


def test_ttl_cache_and_refresh_failure_keeps_old_list():
    server = FakeServer(tools=[tool_dict("a", True)])
    now = {"t": 0.0}

    async def go():
        prov, _, http = provider_for(server, ttl=300, clock=lambda: now["t"])
        try:
            first = await prov.tools()
            n = server.methods().count("tools/list")
            now["t"] = 299
            await prov.tools()
            assert server.methods().count("tools/list") == n  # cached
            now["t"] = 301
            server.fail_next = [httpx.ConnectError("x"), httpx.ConnectError("y")]
            again = await prov.tools()  # refresh fails -> old list
            assert [t.name for t in again] == [t.name for t in first]
            assert await prov.refresh() is True
        finally:
            await http.aclose()

    run(go())


def test_never_loaded_and_failing_returns_empty():
    server = FakeServer()
    server.always_404 = True

    async def go():
        prov, _, http = provider_for(server)
        try:
            return await prov.tools()
        finally:
            await http.aclose()

    assert run(go()) == []
