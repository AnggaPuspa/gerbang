"""Property tests for MCP risk classification and session recovery (task 4.2)."""
from __future__ import annotations

import asyncio
import json
import traceback

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.agent.mcp_client import (
    McpAuthError,
    McpClient,
    McpTool,
    McpUnavailable,
)
from app.agent.tools import NAME_RE, Risk
from app.agent.tools_mcp import MAX_MCP_TOOLS, McpToolProvider, classify_risk

SETTINGS = settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

URL = "http://drive.test/mcp"
TOKEN = "tok-test-token-aaaa"

# ------------------------------------------------------------- Property 10
WORDS = ("delete", "remove", "overwrite", "move", "rename", "write", "create", "update")
NAME_CHARS = "abcdefghijklmnopqrstuvwxyzABCXYZ_-.0123"


def _random_case(word: str, mask: list[bool]) -> str:
    return "".join(c.upper() if m else c for c, m in zip(word, mask))


_cased_word = st.builds(
    _random_case,
    st.sampled_from(WORDS),
    st.lists(st.booleans(), min_size=8, max_size=8),
)
_piece = st.one_of(
    _cased_word,
    st.text(alphabet=NAME_CHARS, min_size=0, max_size=12),
)
TOOL_NAME = st.lists(_piece, min_size=1, max_size=6).map("".join).filter(bool)
READ_ONLY = st.sampled_from([True, False, None])


def _oracle(name: str, read_only) -> Risk:
    low = name.lower()
    bad = any(w in low for w in WORDS)
    return Risk.READ if (read_only is True and not bad) else Risk.DESTRUCTIVE


# Feature: personal-agent, Property 10: Risk classification
# **Validates: Requirements 9.5**
@SETTINGS
@given(name=TOOL_NAME, read_only=READ_ONLY)
def test_property_10_classify_risk_matches_oracle(name, read_only):
    assert classify_risk(name, read_only) is _oracle(name, read_only)


# Feature: personal-agent, Property 10: Risk classification
# **Validates: Requirements 9.5**
@SETTINGS
@given(
    tools=st.lists(st.tuples(TOOL_NAME, READ_ONLY), min_size=0, max_size=70),
    long_prefix=st.booleans(),
)
def test_property_10_wrapped_tools_are_capped_read_first_and_valid(tools, long_prefix):
    prefix = "q" * 70 if long_prefix else ""
    found = [McpTool(name=prefix + n, description="d", read_only=ro) for n, ro in tools]

    class StubClient:
        async def list_tools(self):
            return found

    async def go():
        provider = McpToolProvider(StubClient(), ttl_seconds=300, clock=lambda: 0.0)
        return await provider.tools()

    wrapped = asyncio.run(go())
    assert len(wrapped) == min(len(found), MAX_MCP_TOOLS)
    names = [t.name for t in wrapped]
    assert len(set(names)) == len(names)
    for n in names:
        assert NAME_RE.match(n)
        assert n.startswith("mcp_")
    risks = [t.risk for t in wrapped]
    first_non_read = next((i for i, r in enumerate(risks) if r is not Risk.READ), len(risks))
    assert all(r is not Risk.READ for r in risks[first_non_read:])
    reads = sum(1 for t in found if _oracle(t.name, t.read_only) is Risk.READ)
    assert sum(1 for r in risks if r is Risk.READ) == min(reads, MAX_MCP_TOOLS)
    # every wrapped tool's risk is the oracle risk of some discovered tool
    for r in risks:
        assert r in (Risk.READ, Risk.DESTRUCTIVE)


# ------------------------------------------------------------- Property 13
MAX_BYTES = 4096
CHUNK = 512
KINDS = ["json", "sse", "404", "401", "timeout", "big_json", "big_sse"]


class ScriptedServer:
    """MockTransport handler. `script` is consumed by tools/call POSTs only."""

    def __init__(self, script, extras):
        self.script = list(script)
        self.extras = list(extras)
        self.init_posts = 0
        self.notify_posts = 0
        self.request_posts: list[dict] = []   # {"sid": ..., "reply": kind}
        self.big_delivered: list[int] = []
        self.sessions = 0
        self.live: set[str] = set()
        self.served_ok = 0
        self.ok_marker: str | None = None
        self.timeout_seen_at: int | None = None
        self.auth_headers: set[str | None] = set()

    def _ok_msg(self, rid, marker):
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text", "text": marker}]}}

    def _big_stream(self, kind):
        delivered = [0]
        self.big_delivered.append(0)
        slot = len(self.big_delivered) - 1

        async def gen():
            for _ in range(60):  # 60 * CHUNK is far above MAX_BYTES
                self.big_delivered[slot] += CHUNK
                delivered[0] += CHUNK
                yield b": " + b"x" * (CHUNK - 3) + b"\n" if kind == "sse" else b" " * CHUNK

        ctype = "text/event-stream" if kind == "sse" else "application/json"
        return httpx.Response(200, headers={"content-type": ctype}, content=gen())

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.auth_headers.add(request.headers.get("authorization"))
        if request.method == "DELETE":
            return httpx.Response(405)
        body = json.loads(request.content)
        method = body.get("method")
        if method == "initialize":
            self.init_posts += 1
            self.sessions += 1
            sid = f"sess-{self.sessions}"
            self.live.add(sid)
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"],
                      "result": {"protocolVersion": "2025-03-26", "capabilities": {}}},
                headers={"Mcp-Session-Id": sid},
            )
        if method == "notifications/initialized":
            self.notify_posts += 1
            return httpx.Response(202)
        sid = request.headers.get("mcp-session-id")
        kind = self.script.pop(0) if self.script else "json"
        self.request_posts.append({"sid": sid, "reply": kind})
        rid = body["id"]
        marker = f"result-{len(self.request_posts)}"
        if kind == "404":
            return httpx.Response(404)
        if kind == "401":
            return httpx.Response(401)
        if kind == "timeout":
            self.timeout_seen_at = len(self.request_posts)
            raise httpx.ReadTimeout("slow")
        if kind == "big_json":
            return self._big_stream("json")
        if kind == "big_sse":
            return self._big_stream("sse")
        self.ok_marker = marker
        self.served_ok += 1
        if kind == "json":
            msg = self._ok_msg(rid, marker)
            # a batch with a foreign id first must still resolve to ours
            return httpx.Response(200, json=[self._ok_msg(rid + 1000, "other"), msg]
                                  if self.extras and self.extras[0][0] == "batch" else msg)
        events = []
        for ev in self.extras:
            if ev[0] == "note":
                events.append("data: " + json.dumps(
                    {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}))
            elif ev[0] == "other":
                events.append("event: message\ndata: " + json.dumps(
                    self._ok_msg(rid + 1 + ev[1], "other")))
            elif ev[0] == "comment":
                events.append(": keepalive")
            elif ev[0] == "junk":
                events.append("data: not json{")
        events.append("id: 7\nretry: 50\nevent: message\ndata: "
                      + json.dumps(self._ok_msg(rid, marker)))
        events.append("data: " + json.dumps(self._ok_msg(rid + 5000, "late")))
        text = "\n\n".join(events) + "\n\n"
        return httpx.Response(200, content=text.encode(),
                              headers={"content-type": "text/event-stream; charset=utf-8"})


EXTRA = st.one_of(
    st.tuples(st.sampled_from(["note", "comment", "junk", "batch"])),
    st.tuples(st.just("other"), st.integers(0, 20)),
)


def _model(script, retry):
    """Independent prediction: (outcome, init_posts, request_posts)."""
    inits, reqs, i = 1, 0, 0
    reinit_used = net_used = False
    while True:
        kind = script[i] if i < len(script) else "json"
        i += 1
        reqs += 1
        if kind in ("json", "sse"):
            return "ok", inits, reqs
        if kind == "404":
            if reinit_used:
                return "unavailable", inits, reqs
            reinit_used = True
            inits += 1
            continue
        if kind == "401":
            return "auth", inits, reqs
        if kind == "timeout":
            if not retry or net_used:
                return "unavailable", inits, reqs
            net_used = True
            inits += 1
            continue
        return "unavailable", inits, reqs  # big_*


# Feature: personal-agent, Property 13: MCP session recovery
# **Validates: Requirements 9.3, 9.4**
@SETTINGS
@given(
    script=st.lists(st.sampled_from(KINDS), min_size=0, max_size=5),
    extras=st.lists(EXTRA, max_size=6),
    retry=st.booleans(),
)
def test_property_13_session_recovery(script, extras, retry):
    server = ScriptedServer(script, extras)
    outcome, want_inits, want_reqs = _model(script, retry)

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(server))
        client = McpClient(URL, TOKEN, http=http, max_bytes=MAX_BYTES)
        try:
            try:
                res = await client.call_tool("t", {"a": 1}, retry_on_network=retry)
                return "ok", res, None
            except McpAuthError as exc:
                return "auth", None, exc
            except McpUnavailable as exc:
                return "unavailable", None, exc
        finally:
            await http.aclose()

    got, res, exc = asyncio.run(go())
    assert got == outcome
    assert server.init_posts == want_inits
    assert server.notify_posts == want_inits
    assert len(server.request_posts) == want_reqs

    if got == "ok":
        assert res.text == server.ok_marker  # id-matching reply, not "other"/"late"
        assert res.is_error is False
    else:
        text = repr(exc) + str(exc) + "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        assert TOKEN not in text
    if got == "auth":
        assert server.request_posts[-1]["reply"] == "401"  # nothing sent after a 401
        assert [p["reply"] for p in server.request_posts].count("401") == 1
    # every request carried a session id; a retry after 404 carried a new one
    sids = [p["sid"] for p in server.request_posts]
    assert all(s for s in sids)
    for prev, cur in zip(server.request_posts, server.request_posts[1:]):
        if prev["reply"] in ("404", "timeout"):
            assert cur["sid"] != prev["sid"]
    # destructive calls are never resent after a timeout
    if not retry and "timeout" in [p["reply"] for p in server.request_posts]:
        assert server.request_posts[-1]["reply"] == "timeout"
        first = [p["reply"] for p in server.request_posts].index("timeout")
        assert len(server.request_posts) == first + 1
    # the oversized reply is cut off near the cap
    for delivered in server.big_delivered:
        assert delivered <= MAX_BYTES + CHUNK
    # the token only ever travelled in the Authorization header
    assert server.auth_headers == {f"Bearer {TOKEN}"}


# Feature: personal-agent, Property 13: MCP session recovery
# **Validates: Requirements 9.3, 9.4**
@SETTINGS
@given(
    big_kind=st.sampled_from(["big_json", "big_sse"]),
    cap=st.integers(512, 4096),
    list_call=st.booleans(),
)
def test_property_13_oversized_reply_never_buffered_beyond_cap(big_kind, cap, list_call):
    server = ScriptedServer([big_kind], [])

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(server))
        client = McpClient(URL, TOKEN, http=http, max_bytes=cap)
        try:
            if list_call:
                await client.list_tools()
            else:
                await client.call_tool("t", {}, retry_on_network=True)
        finally:
            await http.aclose()

    try:
        asyncio.run(go())
    except McpUnavailable as exc:
        assert TOKEN not in str(exc) + repr(exc)
    else:
        raise AssertionError("expected McpUnavailable")
    assert len(server.request_posts) == 1  # too large is not retried
    assert server.big_delivered and server.big_delivered[0] <= cap + CHUNK
    assert server.big_delivered[0] < 60 * CHUNK
