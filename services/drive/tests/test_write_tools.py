"""Write tools through MCP: registration, annotations, errors, auth, config, ingest."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from starlette.testclient import TestClient

from app.config import ConfigError, Settings
from app.ingest import IngestService
from app.main import create_app
from app.mcp_server import build_mcp_server
from app.paths import Drive
from app.writer import DriveWriter, write_supported
from tests.conftest import TOKEN
from tests.mock_hindsight import MockHindsight

READ_TOOLS = {
    "list_files", "get_file_info", "read_file", "search_files", "ingest_status", "trigger_ingest",
}
# Registered only when LMS_ENABLED=true (off by default).
LMS_SNAPSHOT_TOOLS = {"lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status"}
PREVIEW_TOOLS = {"create_preview_link"}
WRITE_TOOLS = {"write_file", "append_file", "create_folder", "move_path", "delete_path"}

pytestmark = pytest.mark.skipif(not write_supported(), reason="needs POSIX dir_fd support")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def rw_server(drive: Drive, ingest: IngestService):
    return build_mcp_server(drive, ingest, 1024 * 1024, writer=DriveWriter(drive))


@pytest.fixture
async def rw_client(rw_server):
    async with Client(rw_server, raise_exceptions=True) as c:
        yield c


@pytest.fixture
async def ro_server(drive: Drive, ingest: IngestService):
    return build_mcp_server(drive, ingest, 1024 * 1024)


@pytest.fixture
async def ro_client(ro_server):
    async with Client(ro_server, raise_exceptions=True) as c:
        yield c


async def call(client: Client, name: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content[0].text
    return result.structured_content


async def call_error(client: Client, name: str, **args: Any) -> str:
    result = await client.call_tool(name, args)
    assert result.is_error
    return result.content[0].text


# -- registration and annotations ------------------------------------------------------


@pytest.mark.anyio
async def test_write_disabled_means_no_write_tools(ro_client: Client, ro_server) -> None:
    tools = {t.name for t in (await ro_client.list_tools()).tools}
    assert tools == READ_TOOLS | LMS_SNAPSHOT_TOOLS
    result = await ro_client.call_tool("write_file", {"path": "notes/x.md", "content": "x"})
    assert result.is_error
    assert "nothing on the drive can be modified" in ro_server.instructions


@pytest.mark.anyio
async def test_write_enabled_adds_five_tools_and_keeps_the_ten(rw_client: Client, rw_server) -> None:
    tools = {t.name: t for t in (await rw_client.list_tools()).tools}
    assert set(tools) == READ_TOOLS | LMS_SNAPSHOT_TOOLS | WRITE_TOOLS
    for name in READ_TOOLS - {"trigger_ingest"}:
        assert tools[name].annotations.read_only_hint is True
    assert "Write mode is ENABLED" in rw_server.instructions
    assert "nothing on the drive can be modified" not in rw_server.instructions


@pytest.mark.anyio
async def test_annotations_reflect_risk(rw_client: Client) -> None:
    ann = {t.name: t.annotations for t in (await rw_client.list_tools()).tools}
    for name in WRITE_TOOLS:
        assert ann[name].read_only_hint is False
        assert ann[name].open_world_hint is False
    assert (ann["write_file"].destructive_hint, ann["write_file"].idempotent_hint) == (True, True)
    assert (ann["append_file"].destructive_hint, ann["append_file"].idempotent_hint) == (False, False)
    assert (ann["create_folder"].destructive_hint, ann["create_folder"].idempotent_hint) == (False, True)
    assert (ann["move_path"].destructive_hint, ann["move_path"].idempotent_hint) == (True, False)
    assert (ann["delete_path"].destructive_hint, ann["delete_path"].idempotent_hint) == (True, False)


@pytest.mark.anyio
async def test_descriptions_state_safety_semantics(rw_client: Client) -> None:
    desc = {t.name: t.description for t in (await rw_client.list_tools()).tools}
    assert "fails if the file already exists" in desc["write_file"] and "DESTRUCTIVE" in desc["write_file"]
    assert "Not idempotent" in desc["append_file"]
    assert "EMPTY" in desc["delete_path"] and "no undo" in desc["delete_path"]
    assert "never a folder" in desc["move_path"]
    assert "ANY file type" in desc["move_path"] and "ANY file type" in desc["delete_path"]
    assert "permanent" in desc["delete_path"].lower() and "Hindsight" in desc["delete_path"]


@pytest.mark.anyio
async def test_schemas(rw_client: Client) -> None:
    tools = {t.name: t for t in (await rw_client.list_tools()).tools}
    assert set(tools["write_file"].input_schema["properties"]) == {"path", "content", "overwrite"}
    assert set(tools["move_path"].input_schema["properties"]) == {"source", "destination", "overwrite"}
    assert tools["write_file"].input_schema["required"] == ["path", "content"]


# -- behaviour through the protocol -----------------------------------------------------


@pytest.mark.anyio
async def test_full_workflow(rw_client: Client, drive_root: Path) -> None:
    out = await call(rw_client, "create_folder", path="notes/2025")
    assert out["status"] == "created"
    out = await call(rw_client, "write_file", path="notes/2025/ide.md", content="# Ide\n")
    assert out == {"status": "created", "path": "notes/2025/ide.md", "size": 6}
    out = await call(rw_client, "append_file", path="notes/2025/ide.md", content="- satu\n")
    assert out["status"] == "appended" and out["size"] == 13
    read = await call(rw_client, "read_file", path="notes/2025/ide.md")
    assert read["content"] == "# Ide\n- satu\n"
    out = await call(rw_client, "move_path", source="notes/2025/ide.md", destination="notes/2025/ide-baru.md")
    assert out["status"] == "moved" and out["path"] == "notes/2025/ide-baru.md"
    out = await call(rw_client, "delete_path", path="notes/2025/ide-baru.md")
    assert out["status"] == "deleted"
    out = await call(rw_client, "delete_path", path="notes/2025")
    assert out["type"] == "directory"
    assert not (drive_root / "notes/2025").exists()


@pytest.mark.anyio
async def test_changes_are_audit_logged_without_content(
    rw_client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="bridge.audit")
    await call(rw_client, "write_file", path="notes/audit.md", content="RAHASIA-ISI")
    await call(rw_client, "delete_path", path="notes/audit.md")
    text = caplog.text
    assert "write_file status=created path=notes/audit.md" in text
    assert "delete_path status=deleted path=notes/audit.md" in text
    assert "RAHASIA-ISI" not in text


@pytest.mark.anyio
async def test_errors_are_tool_errors_with_clear_messages(rw_client: Client, drive_root: Path) -> None:
    assert "overwrite=true" in await call_error(rw_client, "write_file", path="notes/kuliah.md", content="x")
    assert "traversal" in await call_error(rw_client, "write_file", path="../x.md", content="x")
    assert "protected" in await call_error(
        rw_client, "delete_path", path="courses/_lms/snapshot.json"
    )
    assert "not empty" in await call_error(rw_client, "delete_path", path="notes")
    assert "already exists" in await call_error(
        rw_client, "move_path", source="notes/kuliah.md", destination="dokumen/surat.txt"
    )
    assert "not found" in await call_error(rw_client, "delete_path", path="nope.md")
    assert (drive_root / "notes/kuliah.md").read_text().startswith("# Kuliah")


@pytest.mark.anyio
async def test_symlink_escape_per_tool_via_protocol(rw_client: Client, drive_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "luar"
    outside.mkdir()
    (outside / "a.md").write_text("aman")
    (drive_root / "notes" / "luar").symlink_to(outside, target_is_directory=True)
    calls = {
        "write_file": {"path": "notes/luar/n.md", "content": "x"},
        "append_file": {"path": "notes/luar/a.md", "content": "x"},
        "create_folder": {"path": "notes/luar/d"},
        "move_path": {"source": "notes/luar/a.md", "destination": "notes/a.md"},
        "delete_path": {"path": "notes/luar/a.md"},
    }
    for name, args in calls.items():
        assert "symlink" in await call_error(rw_client, name, **args), name
    assert [p.name for p in outside.iterdir()] == ["a.md"] and (outside / "a.md").read_text() == "aman"


@pytest.mark.anyio
async def test_read_only_mount_gives_clear_error(
    rw_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import os

    real = os.open

    def ro_open(path, flags, mode=0o777, *, dir_fd=None):  # type: ignore[no-untyped-def]
        if flags & os.O_CREAT:
            raise OSError(errno.EROFS, "Read-only file system")
        return real(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", ro_open)
    assert "mounted read-only" in await call_error(rw_client, "write_file", path="notes/x.md", content="x")


# -- config -----------------------------------------------------------------------------


def test_config_defaults_keep_write_off() -> None:
    s = Settings.from_env({"DRIVE_MCP_TOKEN": TOKEN})
    assert s.write_enabled is False
    assert s.write_max_bytes == 1024 * 1024 and s.write_max_file_bytes == 5 * 1024 * 1024
    assert s.write_extensions == (".md", ".txt") and s.protected_paths == ()


def test_config_from_env() -> None:
    s = Settings.from_env(
        {
            "DRIVE_MCP_TOKEN": TOKEN,
            "DRIVE_WRITE_ENABLED": "true",
            "DRIVE_WRITE_MAX_MB": "0.5",
            "DRIVE_WRITE_MAX_FILE_MB": "2",
            "DRIVE_WRITE_EXTENSIONS": "md, JSON",
            "DRIVE_PROTECTED_PATHS": "dokumen, projects/app-alpha",
        }
    )
    assert s.write_enabled and s.write_max_bytes == 512 * 1024 and s.write_max_file_bytes == 2 * 1024 * 1024
    assert s.write_extensions == (".md", ".json")
    assert s.protected_paths == ("dokumen", "projects/app-alpha")


@pytest.mark.parametrize(
    "extra",
    [{"DRIVE_WRITE_ENABLED": "maybe"}, {"DRIVE_WRITE_MAX_MB": "0"}, {"DRIVE_WRITE_MAX_MB": "abc"},
     {"DRIVE_WRITE_EXTENSIONS": "a/b"}, {"DRIVE_WRITE_EXTENSIONS": " , "}],
)
def test_bad_config_is_rejected(extra: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({"DRIVE_MCP_TOKEN": TOKEN, **extra})


# -- HTTP app: auth, flag wiring, state DB protection, ingest ---------------------------

INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {},
               "clientInfo": {"name": "pytest", "version": "0"}},
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client: TestClient, method: str, params: dict[str, Any], token: str | None = TOKEN) -> Any:
    headers = dict(HEADERS)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}
    return client.post("/mcp", headers=headers, json=body)


def payload(response: Any) -> dict[str, Any]:
    lines = [ln[5:].strip() for ln in response.text.splitlines() if ln.startswith("data:")]
    return json.loads(lines[-1]) if lines else response.json()


def tool(client: TestClient, name: str, **args: Any) -> dict[str, Any]:
    result = payload(rpc(client, "tools/call", {"name": name, "arguments": args}))["result"]
    return {"error": result["isError"], "text": result["content"][0]["text"],
            "data": result.get("structuredContent")}


def test_http_default_app_is_read_only(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        names = {t["name"] for t in payload(rpc(client, "tools/list", {}))["result"]["tools"]}
        assert names == READ_TOOLS | PREVIEW_TOOLS


def test_http_write_requires_bearer_token(settings: Settings, drive_root: Path) -> None:
    app = create_app(replace(settings, write_enabled=True))
    with TestClient(app) as client:
        for token in (None, "wrong-token-wrong-token-wrong"):
            r = rpc(client, "tools/call",
                    {"name": "write_file", "arguments": {"path": "notes/x.md", "content": "x"}},
                    token=token)
            assert r.status_code == 401
        assert not (drive_root / "notes/x.md").exists()
        assert tool(client, "write_file", path="notes/x.md", content="x")["data"]["status"] == "created"
        names = {t["name"] for t in payload(rpc(client, "tools/list", {}))["result"]["tools"]}
        assert names == READ_TOOLS | PREVIEW_TOOLS | WRITE_TOOLS


def test_http_every_write_tool_unreachable_without_bearer(settings: Settings, drive_root: Path) -> None:
    app = create_app(replace(settings, write_enabled=True))
    (drive_root / "notes").mkdir(exist_ok=True)
    (drive_root / "notes/keep.md").write_text("keep")
    args = {
        "write_file": {"path": "notes/x.md", "content": "x"},
        "append_file": {"path": "notes/x.md", "content": "x"},
        "create_folder": {"path": "baru"},
        "move_path": {"source": "notes/keep.md", "destination": "notes/y.md"},
        "delete_path": {"path": "notes/keep.md"},
    }
    with TestClient(app) as client:
        for name, arguments in args.items():
            r = rpc(client, "tools/call", {"name": name, "arguments": arguments}, token=None)
            assert r.status_code == 401, name
        assert (drive_root / "notes/keep.md").exists()
        assert not (drive_root / "baru").exists()


def test_http_unknown_host_still_refused_in_write_mode(settings: Settings) -> None:
    with TestClient(create_app(replace(settings, write_enabled=True))) as client:
        headers = {**HEADERS, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example.com"}
        assert client.post("/mcp", headers=headers, json=INIT).status_code == 421


def test_state_db_inside_drive_is_protected(settings: Settings, drive_root: Path) -> None:
    db = drive_root / "state" / "bridge.db"
    app = create_app(replace(settings, write_enabled=True, state_db=db,
                             protected_paths=("dokumen",)))
    with TestClient(app) as client:
        assert tool(client, "delete_path", path="state/bridge.db")["error"]
        assert tool(client, "write_file", path="dokumen/x.txt", content="x")["error"]
        assert tool(client, "delete_path", path="state")["error"]
        assert tool(client, "move_path", source="state/bridge.db", destination="notes/b.md")["error"]
    assert db.exists()


def _wait_for(predicate, timeout: float = 15.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_ingest_follows_mcp_writes_end_to_end(active_settings: Settings, drive_root: Path) -> None:
    """Create, append, rename and delete through MCP; Hindsight ends up consistent."""
    settings = replace(active_settings, write_enabled=True, debounce_seconds=0.2,
                       request_interval_seconds=0, scan_interval_seconds=3600)
    hs = MockHindsight()
    app = create_app(settings, hindsight_transport=hs.transport)

    def doc(rel: str, bank: str = "notes") -> dict[str, Any] | None:
        return hs.documents.get((bank, f"drive:{rel}"))

    with TestClient(app) as client:
        _wait_for(lambda: len(hs.documents) == 3)
        baseline = len(hs.requests)

        assert tool(client, "write_file", path="notes/2025/mcp.md", content="# Dari MCP\n")["data"]["status"] == "created"
        _wait_for(lambda: doc("notes/2025/mcp.md") is not None)
        assert "Dari MCP" in json.dumps(doc("notes/2025/mcp.md"))

        tool(client, "append_file", path="notes/2025/mcp.md", content="baris tambahan unik\n")
        _wait_for(lambda: "baris tambahan unik" in json.dumps(doc("notes/2025/mcp.md")))

        assert tool(client, "move_path", source="notes/2025/mcp.md",
                    destination="notes/2025/pindah.md")["data"]["status"] == "moved"
        _wait_for(lambda: doc("notes/2025/pindah.md") is not None
                  and doc("notes/2025/mcp.md") is None)

        assert tool(client, "delete_path", path="notes/2025/pindah.md")["data"]["status"] == "deleted"
        _wait_for(lambda: doc("notes/2025/pindah.md") is None)

        # Moving a file to a folder that is not ingested (dokumen/) removes it from Hindsight.
        assert not tool(client, "move_path", source="notes/kuliah.md", destination="dokumen/kuliah.md")["error"]
        _wait_for(lambda: doc("notes/kuliah.md") is None)

        # Nothing else was deleted, and the temp files never reached Hindsight.
        assert len(hs.deletes) == 3
        assert all(".drive-mcp-" not in r.url.path for r in hs.requests[baseline:])
        assert not [p for p in drive_root.rglob("*") if p.name.startswith(".drive-mcp-")]
        assert client.get("/health").json() == {"status": "ok"}


def test_scan_safety_still_holds_after_writes(ingest: IngestService, drive: Drive, drive_root: Path) -> None:
    """Deleting every file through the writer leaves an empty-looking drive: scan must skip."""
    writer = DriveWriter(drive)
    ingest.scan()
    for child in list(drive_root.iterdir()):
        if child.is_dir():
            for f in sorted(child.rglob("*"), reverse=True):
                if f.is_file() or f.is_symlink():
                    f.unlink()
                else:
                    f.rmdir()
            child.rmdir()
        else:
            child.unlink()
    assert not drive.looks_mounted()
    assert ingest.scan()["skipped"] is True
    assert writer.create_folder("baru")["status"] == "created"
