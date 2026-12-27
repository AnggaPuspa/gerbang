"""Shared setup for the drive upstream tests."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from gateway.app import create_app
from gateway.config import Settings
from tests.conftest import BASE, UPSTREAM_KEY, add_token, make_env
from tests.drive_mock import DRIVE_TOKEN, DriveMock
from tests.upstream_mock import StreamingASGITransport, UpstreamMock

DRIVE_ENV = {"DRIVE_UPSTREAM_ENABLED": "true", "DRIVE_UPSTREAM_MCP_URL": "http://drive-mcp:8000/mcp",
             "DRIVE_UPSTREAM_TOKEN": DRIVE_TOKEN, "LMS_ENABLED": "true", "LMS_GRADES_ENABLED": "true"}
H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
STATIC = "static-key-0123456789abcdefghij"


class Rig:
    def __init__(self, app: Any, client: httpx.AsyncClient, hindsight: UpstreamMock, drive: DriveMock) -> None:
        self.app, self.client, self.hindsight, self.drive = app, client, hindsight, drive
        self._default: str | None = None

    def token(self, name: str = "tok", client_id: str = "client-1") -> str:
        return add_token(self.app, name, client_id=client_id)

    async def rpc(self, payload: Any, token: str | None = None, **headers: str) -> httpx.Response:
        if token is None:
            token = self._default or self.token()
            self._default = token
        return await self.client.post("/mcp", json=payload, headers={**H, "Authorization": f"Bearer {token}", **headers})


def rpc_call(name: str, mid: int = 1, **args: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": {"name": name, "arguments": args}}


def rpc_list(mid: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "method": "tools/list"}


def body_of(resp: httpx.Response) -> Any:
    text = resp.text
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        import json
        return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]
    return resp.json()


def build_rig(tmp_path: Path, clock: Any, enabled: bool = True, **env: str) -> Rig:
    hindsight, drive = UpstreamMock(UPSTREAM_KEY), DriveMock()
    full = {**(DRIVE_ENV if enabled else {}), "STATIC_KEY_TOOL_POLICY": env.pop("STATIC_KEY_TOOL_POLICY", "full"), **env}
    settings = Settings.from_env(make_env(tmp_path, **full))
    up = httpx.AsyncClient(transport=StreamingASGITransport(hindsight), base_url="http://upstream")
    dr = httpx.AsyncClient(transport=StreamingASGITransport(drive), base_url="http://drive-mcp:8000")
    app = create_app(settings, clock=clock, upstream_client=up, drive_client=dr)
    client = httpx.AsyncClient(transport=StreamingASGITransport(app), base_url=BASE)
    return Rig(app, client, hindsight, drive)


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record)


def capture_logs(name: str = "gateway") -> Capture:
    """Attach after create_app (which resets the gateway handlers)."""
    handler = Capture()
    logging.getLogger(name).addHandler(handler)
    return handler


@pytest.fixture
def rig_factory(tmp_path: Path, clock: Any) -> Any:
    return lambda **env: build_rig(tmp_path, clock, **env)


@pytest.fixture
async def rig(rig_factory: Any) -> Any:
    return rig_factory()
