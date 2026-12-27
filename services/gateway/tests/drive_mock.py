"""In-process ASGI stand-in for the drive MCP upstream (stateless streamable HTTP)."""
from __future__ import annotations

import asyncio
import json
from typing import Any

DRIVE_TOKEN = "drive-upstream-token-0123456789"
SNAPSHOT = ["lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status"]
OTHER = ["write_file", "delete_path", "read_file", "create_preview_link",
         "lms_tugas_kumpul", "lms_materi_ambil", "lms_tugas_cek"]


def tool(name: str) -> dict[str, Any]:
    return {"name": name, "title": name.upper(), "description": f"{name} tool",
            "inputSchema": {"type": "object", "properties": {}}, "icons": [{"src": "x"}],
            "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True},
            "_meta": {"secret": "x"}}


class DriveMock:
    def __init__(self, token: str = DRIVE_TOKEN) -> None:
        self.token = token
        self.sse = False
        self.status = 200
        self.pages: list[list[str]] = [[*SNAPSHOT, *OTHER]]
        self.hang = 0.0
        self.body: bytes | None = None  # raw override for any answered request
        self.ctype = "application/json"
        self.call_text = "ok"
        self.call_error: dict[str, Any] | None = None
        self.require_init = False
        self.initialized = False
        self.calls: list[dict[str, Any]] = []

    def tool_calls(self) -> list[str]:
        return [m["params"]["name"] for c in self.calls for m in c["messages"] if m.get("method") == "tools/call"]

    def _answer(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            self.initialized = self.initialized or method == "notifications/initialized"
            return None
        params = msg.get("params") or {}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {}}}
        if self.require_init and not self.initialized:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32600, "message": "Missing session ID"}}
        if method == "tools/list":
            page = int(params.get("cursor") or 0)
            result: dict[str, Any] = {"tools": [tool(n) for n in self.pages[page]]}
            if page + 1 < len(self.pages):
                result["nextCursor"] = str(page + 1)
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        if method == "tools/call":
            if self.call_error:
                return {"jsonrpc": "2.0", "id": mid, "error": self.call_error}
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [
                {"type": "text", "text": f"{self.call_text} {params.get('name')}"}], "isError": False}}
        return {"jsonrpc": "2.0", "id": mid, "result": {}}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        body = b""
        while True:
            event = await receive()
            body += event.get("body", b"")
            if not event.get("more_body"):
                break
        headers = {k.decode(): v.decode() for k, v in scope["headers"]}
        try:
            msg = json.loads(body)
        except ValueError:
            msg = {}
        self.calls.append({"path": scope["path"], "headers": headers, "messages": [msg]})
        if headers.get("authorization") != f"Bearer {self.token}":
            await self._reply(send, 401, "application/json", b'{"error":"no"}')
            return
        if self.hang:
            await asyncio.sleep(self.hang)
        if self.status != 200:
            await self._reply(send, self.status, "application/json", b"{}")
            return
        if self.body is not None:
            await self._reply(send, 200, self.ctype, self.body)
            return
        answer = self._answer(msg)
        if answer is None:
            await self._reply(send, 202, "application/json", b"")
        elif self.sse:
            data = b"event: message\ndata: " + json.dumps(answer).encode() + b"\n\n"
            await self._reply(send, 200, "text/event-stream", data)
        else:
            extra = [(b"mcp-session-id", b"drive-sess"), (b"set-cookie", b"a=b")]
            await self._reply(send, 200, "application/json", json.dumps(answer).encode(), extra)

    async def _reply(self, send: Any, status: int, ctype: str, body: bytes,
                     extra: list[tuple[bytes, bytes]] | None = None) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()), *(extra or [])]})
        await send({"type": "http.response.body", "body": body})
