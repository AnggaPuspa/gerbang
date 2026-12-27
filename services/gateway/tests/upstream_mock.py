"""In-process ASGI stand-in for the upstream MCP server, plus a streaming ASGI transport for httpx."""
from __future__ import annotations

import asyncio
import gzip
import json
from typing import Any

import httpx

TOOL_NAMES = ["list_banks", "recall", "reflect", "retain", "sync_retain", "delete_bank", "clear_memories"]


class UpstreamMock:
    def __init__(self, api_key: str = "upstream-secret-key-value") -> None:
        self.api_key = api_key
        self.instructions = ""
        self.sse = False
        self.hold_after_first = False  # SSE: wait for `gate` after the first event
        self.gate = asyncio.Event()
        self.finished = asyncio.Event()
        self.status = 200
        self.delay = 0.0  # seconds to wait before answering any request
        self.gzip = ""  # "negotiate": gzip when the client accepts it; "always": even when it does not
        self.override: tuple[str, bytes] | None = None  # (content type or "", body) for tools/list requests
        self.calls: list[dict[str, Any]] = []  # one entry per received HTTP request

    def tool_calls(self) -> list[str]:
        return [m["params"]["name"] for c in self.calls for m in c["messages"]
                if m.get("method") == "tools/call"]

    def _answer(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            return None
        if method == "initialize":
            result: dict[str, Any] = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                      "serverInfo": {"name": "mock", "version": "1"}}
            if self.instructions is not None:
                result["instructions"] = self.instructions
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object"}}
                                for n in TOOL_NAMES]}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": f"ok {msg['params']['name']}"}]}
        else:
            result = {}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        body = b""
        while True:
            event = await receive()
            body += event.get("body", b"")
            if not event.get("more_body"):
                break
        headers = {k.decode(): v.decode() for k, v in scope["headers"]}
        try:
            data = json.loads(body) if body else []
        except ValueError:
            data = []
        messages = data if isinstance(data, list) else [data]
        self.calls.append({"method": scope["method"], "path": scope["path"], "headers": headers,
                           "messages": messages})
        if self.delay:
            await asyncio.sleep(self.delay)
        if headers.get("authorization") != f"Bearer {self.api_key}":
            await self._reply(send, 401, "application/json", b'{"error":"bad key"}')
            return
        if self.status != 200:
            await self._reply(send, self.status, "application/json", b"{}")
            return
        if self.override and any(m.get("method") == "tools/list" for m in messages if isinstance(m, dict)):
            await self._reply(send, 200, *self.override)
            return
        answers = [a for a in (self._answer(m) for m in messages if isinstance(m, dict)) if a]
        if not answers:
            await self._reply(send, 202, "application/json", b"")
        elif self.sse:
            await self._sse(send, answers)
        else:
            payload = answers if isinstance(data, list) else answers[0]
            body = json.dumps(payload).encode()
            extra = [(b"mcp-session-id", b"sess-1"), (b"set-cookie", b"a=b"), (b"x-leak", b"1")]
            if self.gzip == "always" or (self.gzip and "gzip" in headers.get("accept-encoding", "")):
                body = gzip.compress(body)
                extra.append((b"content-encoding", b"gzip"))
            await self._reply(send, 200, "application/json", body, extra)

    async def _reply(self, send: Any, status: int, ctype: str, body: bytes,
                     extra: list[tuple[bytes, bytes]] | None = None) -> None:
        headers = [*([(b"content-type", ctype.encode())] if ctype else []), *(extra or [])]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def _sse(self, send: Any, answers: list[dict[str, Any]]) -> None:
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "working"}}
        first = b"id: 1\r\nevent: message\r\ndata: " + json.dumps(note).encode() + b"\r\n\r\n"
        await send({"type": "http.response.body", "body": first, "more_body": True})
        if self.hold_after_first:
            await self.gate.wait()
        for answer in answers:
            body = b"event: message\ndata: " + json.dumps(answer).encode() + b"\n\n"
            half = len(body) // 2  # split mid-event to exercise reassembly
            await send({"type": "http.response.body", "body": body[:half], "more_body": True})
            await asyncio.sleep(0)
            await send({"type": "http.response.body", "body": body[half:], "more_body": True})
        self.finished.set()
        await send({"type": "http.response.body", "body": b"", "more_body": False})


class _Stream(httpx.AsyncByteStream):
    def __init__(self, queue: asyncio.Queue[Any], task: asyncio.Task[None], disconnect: asyncio.Event) -> None:
        self.queue, self.task, self.disconnect = queue, task, disconnect

    async def __aiter__(self) -> Any:
        while True:
            msg = await self.queue.get()
            if msg is None:
                return
            if isinstance(msg, Exception):
                raise msg
            if msg.get("body"):
                yield msg["body"]
            if not msg.get("more_body"):
                return

    async def aclose(self) -> None:
        self.disconnect.set()
        if not self.task.done():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


class StreamingASGITransport(httpx.AsyncBaseTransport):
    """Like httpx.ASGITransport, but hands body chunks over as the app sends them."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": request.method,
            "headers": [(k.lower(), v) for k, v in request.headers.raw], "scheme": request.url.scheme,
            "path": request.url.path, "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query, "server": ("testserver", 80), "client": ("127.0.0.1", 1),
            "root_path": "",
        }
        queue: asyncio.Queue[Any] = asyncio.Queue()
        disconnect, sent = asyncio.Event(), False

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            await queue.put(message)

        async def run() -> None:
            try:
                await self.app(scope, receive, send)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # surface app errors to the caller
                await queue.put(exc)
            else:
                await queue.put(None)

        task = asyncio.create_task(run())
        start = await queue.get()
        if isinstance(start, Exception):
            raise start
        return httpx.Response(start["status"], headers=start.get("headers", []),
                              stream=_Stream(queue, task, disconnect))
