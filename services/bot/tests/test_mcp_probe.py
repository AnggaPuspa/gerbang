"""Tests for scripts/mcp_probe.py with httpx.MockTransport (no network)."""
from __future__ import annotations

import asyncio
import json

import httpx

from scripts import mcp_probe

TOKEN = "tok-test-secret-bbbb"
SID = "sess-SECRET-77"
URL = "http://drive.test/mcp?key=QUERYSECRET"

TOOLS = [
    {"name": "search_files", "inputSchema": {}, "annotations": {"readOnlyHint": True}},
    {"name": "delete_file", "inputSchema": {}, "annotations": {"readOnlyHint": True}},
    {"name": "upload", "inputSchema": {}},
]


def _server(*, session: bool = True, status: int | None = None, error=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if error is not None:
            raise error
        if status is not None:
            return httpx.Response(status)
        if req.method == "DELETE":
            return httpx.Response(204)
        body = json.loads(req.content)
        method = body.get("method")
        if "id" not in body:
            return httpx.Response(202)
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {}}
            headers = {"Mcp-Session-Id": SID} if session else {}
        else:
            result = {"tools": TOOLS}
            headers = {}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": result}, headers=headers
        )

    return handler


def _run(handler, url: str = URL, token: str = TOKEN) -> tuple[int, str]:
    lines: list[str] = []

    async def go() -> int:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await mcp_probe.probe(url, token, http=http, out=lines.append)

    code = asyncio.run(go())
    return code, "\n".join(lines)


def test_success_with_session_id():
    code, text = _run(_server())
    assert code == 0
    assert "2025-03-26" in text
    assert "Session id assigned: yes" in text
    assert SID not in text
    assert "search_files read_only=true risk=read" in text
    assert "delete_file read_only=true risk=destructive" in text
    assert "upload read_only=unset risk=destructive" in text
    assert text.splitlines()[-1] == "Tools: 3"


def test_success_without_session_id():
    code, text = _run(_server(session=False))
    assert code == 0
    assert "Session id assigned: no" in text
    assert text.splitlines()[-1] == "Tools: 3"


def test_auth_error_exit_code_and_type_only():
    code, text = _run(_server(status=401))
    assert code == 1
    assert "McpAuthError" in text
    assert "401" not in text


def test_unreachable():
    code, text = _run(_server(error=httpx.ConnectError("boom QUERYSECRET")))
    assert code == 1
    assert "McpUnavailable" in text
    assert "boom" not in text


def test_server_error_exit_code():
    code, text = _run(_server(status=500))
    assert code == 1 and "McpUnavailable" in text


def test_token_and_query_never_printed():
    for handler in (_server(), _server(status=403), _server(error=httpx.ReadTimeout("x"))):
        _, text = _run(handler)
        assert TOKEN not in text
        assert "QUERYSECRET" not in text
        assert "drive.test" not in text


def test_usage_errors_exit_2():
    for bad in ("", "ftp://x/y", "not a url"):
        code, text = _run(_server(), url=bad)
        assert code == 2
        assert TOKEN not in text


def test_main_without_url_exits_2(monkeypatch, capsys):
    monkeypatch.delenv("MCP_SERVER_URL", raising=False)
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    assert mcp_probe.main() == 2
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err
