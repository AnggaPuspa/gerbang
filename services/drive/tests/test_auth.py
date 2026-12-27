from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import TOKEN

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def client(settings: Settings):
    with TestClient(create_app(settings)) as c:
        yield c


def _sse_json(text: str) -> dict:
    lines = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    return json.loads(lines[-1]) if lines else json.loads(text)


def test_health_needs_no_auth_and_leaks_nothing(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert TOKEN not in response.text


@pytest.mark.parametrize(
    "auth",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong-token",
        f"Basic {TOKEN}",
        f"Bearer {TOKEN}x",
        f"Bearer {TOKEN[:-1]}",
        TOKEN,
    ],
)
def test_mcp_rejects_missing_or_wrong_token(client: TestClient, auth: str | None) -> None:
    headers = dict(MCP_HEADERS)
    if auth is not None:
        headers["Authorization"] = auth
    response = client.post("/mcp", headers=headers, json=INIT)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_other_paths_are_protected_too(client: TestClient) -> None:
    assert client.get("/").status_code == 401
    assert client.get("/healthz").status_code == 401
    assert client.get("/health/extra").status_code == 401


def test_valid_token_reaches_mcp(client: TestClient) -> None:
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}"}
    response = client.post("/mcp", headers=headers, json=INIT)
    assert response.status_code == 200
    payload = _sse_json(response.text)
    assert payload["result"]["serverInfo"]["name"] == "gerbang-drive"

    response = client.post(
        "/mcp",
        headers={**headers, "Mcp-Protocol-Version": "2025-03-26"},
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert response.status_code == 200
    names = {t["name"] for t in _sse_json(response.text)["result"]["tools"]}
    assert names == {
        "list_files",
        "get_file_info",
        "read_file",
        "search_files",
        "ingest_status",
        "trigger_ingest",
        "lms_jadwal",
        "lms_tugas",
        "lms_cari_materi",
        "lms_status",
        "create_preview_link",
    }


def test_bearer_scheme_is_case_insensitive(client: TestClient) -> None:
    headers = {**MCP_HEADERS, "Authorization": f"bearer {TOKEN}"}
    assert client.post("/mcp", headers=headers, json=INIT).status_code == 200


def test_unknown_host_is_refused(client: TestClient) -> None:
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example.com"}
    assert client.post("/mcp", headers=headers, json=INIT).status_code == 421


def test_exempt_prefixes_are_exact_and_http_only() -> None:
    import asyncio

    from app.auth import BearerAuthMiddleware

    seen: list[str] = []

    async def inner(scope, receive, send):
        seen.append(scope["path"])

    mw = BearerAuthMiddleware(inner, "t" * 30, exempt_prefixes=("/p/",))
    sent: list[dict] = []

    async def send(msg):
        sent.append(msg)

    async def go(path: str, kind: str = "http") -> None:
        await mw({"type": kind, "path": path, "headers": []}, None, send)

    for path in ("/p/x", "/p/", "/p/x/raw"):
        asyncio.run(go(path))
    for path in ("/p", "/P/x", "/pp/x", "//p/x", "/p/../mcp", "/p/a/../b", "/p/a\\b", "/mcp"):
        asyncio.run(go(path))
    asyncio.run(go("/p/x", "websocket"))
    assert seen == ["/p/x", "/p/", "/p/x/raw"]
    assert sum(1 for m in sent if m.get("status") == 401) == 8
