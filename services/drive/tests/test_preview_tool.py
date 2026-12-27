"""MCP tool create_preview_link: output, errors, annotations, registration, audit."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from mcp import Client
from starlette.testclient import TestClient

from app.config import Settings
from app.ingest import IngestService
from app.main import create_app
from app.mcp_server import build_mcp_server
from app.paths import Drive
from app.preview.files import SUPPORTED_EXTENSIONS, PreviewPolicy
from app.preview.service import PreviewService
from app.preview.tokens import TokenSigner
from app.writer import write_supported
from tests.conftest import TOKEN
from tests.helpers import write
from tests.test_write_tools import (
    LMS_SNAPSHOT_TOOLS,
    PREVIEW_TOOLS,
    READ_TOOLS,
    WRITE_TOOLS,
    payload,
    rpc,
)

NOW = 1_700_000_000.0


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def service(drive: Drive) -> PreviewService:
    policy = PreviewPolicy(drive, max_bytes=1024 * 1024, text_max_bytes=512 * 1024)
    return PreviewService(
        drive, TokenSigner(b"s" * 32), policy, "https://drive.example.com", 1800, clock=lambda: NOW
    )


@pytest.fixture
async def client(drive: Drive, ingest: IngestService, service: PreviewService):
    server = build_mcp_server(drive, ingest, 1024 * 1024, preview=service)
    async with Client(server, raise_exceptions=True) as c:
        yield c


async def call(client: Client, **args: Any):
    return await client.call_tool("create_preview_link", args)


@pytest.mark.anyio
@pytest.mark.parametrize("ext", SUPPORTED_EXTENSIONS)
async def test_link_for_every_supported_extension(client, drive_root, service, ext) -> None:
    write(drive_root, f"all/f{ext}", b"hello")
    result = await call(client, path=f"all/f{ext}")
    assert not result.is_error
    data = result.structured_content
    assert data["ok"] is True
    assert data["url"].startswith("https://drive.example.com/p/")
    assert data["filename"] == f"f{ext}" and data["extension"] == ext and data["size"] == 5
    assert data["type"] in {"pdf", "markdown", "image", "text", "csv", "docx", "xlsx"}
    assert data["expires_in_seconds"] == 1800
    assert data["expires_at"] == datetime.fromtimestamp(NOW + 1800, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    token = data["url"].rsplit("/", 1)[1]
    assert service.signer.verify(token, NOW) == f"all/f{ext}"


@pytest.mark.anyio
async def test_path_is_canonicalized_and_token_hides_nothing_secret(client, service) -> None:
    result = await call(client, path="/dokumen//./surat.txt")
    token = result.structured_content["url"].rsplit("/", 1)[1]
    assert service.signer.verify(token, NOW) == "dokumen/surat.txt"
    assert TOKEN not in str(result.structured_content)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "needle"),
    [
        ("files/x.pptx", "cannot be previewed"),
        ("files/x.db", "cannot be previewed"),
        ("files/x.exe", "Supported: .pdf"),
        ("files/noext", "no extension"),
        ("files/.hidden.txt", "not found"),
        ("files/missing.pdf", "not found"),
        ("files", "directory"),
        ("files/dir.pdf", "directory"),
        ("courses/_lms/data.json", "protected"),
        ("../outside.txt", "traversal"),
        ("", "directory"),
        ("files/big.pdf", "too large"),
    ],
)
async def test_rejections(client, drive_root, path, needle) -> None:
    write(drive_root, "files/x.pptx", b"PK")
    write(drive_root, "files/x.db", b"SQLite")
    write(drive_root, "files/x.exe", b"MZ")
    write(drive_root, "files/noext", b"x")
    write(drive_root, "files/.hidden.txt", b"x")
    (drive_root / "files/dir.pdf").mkdir()
    write(drive_root, "courses/_lms/data.json", "{}")
    write(drive_root, "files/big.pdf", b"%PDF" + b"0" * (1024 * 1024))
    result = await client.call_tool("create_preview_link", {"path": path})
    assert result.is_error
    assert needle in result.content[0].text


@pytest.mark.anyio
async def test_symlinks_rejected(client, drive_root, tmp_path) -> None:
    outside = tmp_path / "o.txt"
    outside.write_text("secret")
    write(drive_root, "files/real.txt", "r")
    os.symlink(outside, drive_root / "files/out.txt")
    os.symlink(drive_root / "files/real.txt", drive_root / "files/in.txt")
    for name in ("out.txt", "in.txt"):
        assert (await call(client, path=f"files/{name}")).is_error


@pytest.mark.anyio
async def test_annotations_and_description(client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    tool = tools["create_preview_link"]
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.open_world_hint is False
    for ext in SUPPORTED_EXTENSIONS:
        assert ext in tool.description
    assert set(tools) == READ_TOOLS | LMS_SNAPSHOT_TOOLS | PREVIEW_TOOLS
    for name in READ_TOOLS - {"trigger_ingest"}:
        assert tools[name].annotations.read_only_hint is True


@pytest.mark.anyio
async def test_not_registered_without_service(drive: Drive, ingest: IngestService) -> None:
    server = build_mcp_server(drive, ingest, 1024 * 1024)
    async with Client(server, raise_exceptions=True) as c:
        assert {t.name for t in (await c.list_tools()).tools} == READ_TOOLS | LMS_SNAPSHOT_TOOLS
    assert "create_preview_link" not in server.instructions


@pytest.mark.anyio
async def test_instructions_mention_tool(drive: Drive, ingest: IngestService, service) -> None:
    server = build_mcp_server(drive, ingest, 1024 * 1024, preview=service)
    assert "create_preview_link" in server.instructions
    assert "nothing on the drive can be modified" in server.instructions


@pytest.mark.anyio
async def test_audit_logs_creation_and_rejection_without_token(client, caplog) -> None:
    caplog.set_level(logging.INFO, logger="bridge.audit")
    ok = await call(client, path="dokumen/surat.txt")
    await call(client, path="files/x.pptx")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "preview_link status=created path='dokumen/surat.txt'" in text
    assert "preview_link status=rejected path='files/x.pptx'" in text
    assert ok.structured_content["url"].rsplit("/", 1)[1] not in text
    assert TOKEN not in text


# -- through the real app ----------------------------------------------------------------------


def tool(client: TestClient, **args: Any) -> dict[str, Any]:
    result = payload(rpc(client, "tools/call", {"name": "create_preview_link", "arguments": args}))["result"]
    return {"error": result["isError"], "data": result.get("structuredContent")}


def test_tool_counts_and_end_to_end(settings: Settings) -> None:
    with TestClient(create_app(settings)) as c:
        names = {t["name"] for t in payload(rpc(c, "tools/list", {}))["result"]["tools"]}
        assert len(names) == 7 and names == READ_TOOLS | PREVIEW_TOOLS
        out = tool(c, path="dokumen/surat.txt")
        assert not out["error"]
        url = out["data"]["url"]
        assert url.startswith("https://drive-mcp.example.com/p/")
        # no Bearer needed on the link itself
        r = c.get(url.replace("https://drive-mcp.example.com", "") + "/raw", headers={"Range": "bytes=0-3"})
        assert r.status_code == 206 and len(r.content) == 4
        assert re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", url.rsplit("/", 1)[1])
        assert TOKEN not in url


@pytest.mark.skipif(not write_supported(), reason="needs POSIX dir_fd support")
def test_tool_count_with_write_is_16(settings: Settings) -> None:
    with TestClient(create_app(replace(settings, write_enabled=True))) as c:
        names = {t["name"] for t in payload(rpc(c, "tools/list", {}))["result"]["tools"]}
        assert len(names) == 12 and names == READ_TOOLS | PREVIEW_TOOLS | WRITE_TOOLS


def test_preview_disabled_means_no_tool(settings: Settings) -> None:
    with TestClient(create_app(replace(settings, preview_enabled=False))) as c:
        names = {t["name"] for t in payload(rpc(c, "tools/list", {}))["result"]["tools"]}
        assert names == READ_TOOLS and len(names) == 6


def test_explicit_signing_key_is_used(settings: Settings) -> None:
    key = "explicit-signing-key-aaaaaaaaaaaaa"
    app = create_app(replace(settings, preview_signing_key=key))
    other = create_app(settings)
    with TestClient(app) as c, TestClient(other) as c2:
        url = tool(c, path="dokumen/surat.txt")["data"]["url"]
        path = "/p/" + url.rsplit("/", 1)[1]
        assert c.get(path + "/raw").status_code == 200
        assert c2.get(path + "/raw").status_code == 401  # different key, different server
        assert key not in url
