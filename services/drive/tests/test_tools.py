"""MCP tools, called through the SDK's in-memory client."""

from __future__ import annotations

from typing import Any

import pytest
from mcp import Client

from app.ingest import IngestService
from app.mcp_server import build_mcp_server
from app.paths import Drive

pytestmark = pytest.mark.anyio

MB = 1024 * 1024


@pytest.fixture
async def client(drive: Drive, ingest: IngestService):
    server = build_mcp_server(drive, ingest, max_extract_bytes=MB)
    async with Client(server, raise_exceptions=True) as c:
        yield c


async def call(client: Client, name: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(name, args)
    assert not result.is_error, result.content[0].text
    return result.structured_content


async def call_error(client: Client, name: str, **args: Any) -> str:
    result = await client.call_tool(name, args)
    assert result.is_error
    return result.content[0].text


async def test_tools_are_listed_with_read_only_hints(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {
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
    }
    read_only = (
        "list_files", "get_file_info", "read_file", "search_files", "ingest_status",
        "lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status",
    )
    for name in read_only:
        assert tools[name].annotations.read_only_hint is True
    assert tools["trigger_ingest"].annotations.destructive_hint is False
    assert set(tools["read_file"].input_schema["properties"]) == {"path", "offset", "max_chars"}


async def test_list_root_hides_hidden_entries(client: Client) -> None:
    data = await call(client, "list_files")
    names = [e["name"] for e in data["entries"]]
    assert names == ["courses", "dokumen", "notes", "projects", "config.yaml"]
    assert data["truncated"] is False


async def test_list_recursive_and_limit(client: Client) -> None:
    data = await call(client, "list_files", path="notes", recursive=True)
    paths = {e["path"] for e in data["entries"]}
    assert paths == {"notes/sub", "notes/sub/deep.txt", "notes/kuliah.md", "notes/foto.png"}
    limited = await call(client, "list_files", path="", recursive=True, limit=2)
    assert limited["count"] == 2 and limited["truncated"] is True


async def test_list_rejects_traversal_and_hidden(client: Client) -> None:
    assert "traversal" in await call_error(client, "list_files", path="../")
    assert "not found" in await call_error(client, "list_files", path="lost+found")
    assert "not found" in await call_error(client, "list_files", path="notes/.obsidian")
    assert "not a folder" in await call_error(client, "list_files", path="config.yaml")


async def test_read_markdown(client: Client) -> None:
    data = await call(client, "read_file", path="notes/kuliah.md")
    assert data["kind"] == "text"
    assert data["content"].startswith("# Kuliah")
    assert data["truncated"] is False and "next_offset" not in data


async def test_read_paging(client: Client) -> None:
    first = await call(client, "read_file", path="notes/kuliah.md", max_chars=8)
    assert first["content"] == "# Kuliah" and first["truncated"] is True
    second = await call(client, "read_file", path="notes/kuliah.md", offset=first["next_offset"])
    assert second["content"].startswith("\nMateri")


async def test_read_pdf_and_docx(client: Client) -> None:
    pdf = await call(client, "read_file", path="courses/makalah.pdf")
    assert pdf["kind"] == "pdf" and "Halaman satu makalah" in pdf["content"]
    docx = await call(client, "read_file", path="courses/laporan.docx")
    assert docx["kind"] == "docx" and "Laporan praktikum jaringan" in docx["content"]


async def test_read_dokumen_is_allowed(client: Client) -> None:
    data = await call(client, "read_file", path="dokumen/surat.txt")
    assert "Surat keterangan" in data["content"]
    pdf = await call(client, "read_file", path="dokumen/scan.pdf")
    assert "Dokumen penting" in pdf["content"]


async def test_read_refuses_secrets_traversal_and_binaries(client: Client) -> None:
    assert "not found" in await call_error(client, "read_file", path=".secret.txt")
    assert "not found" in await call_error(client, "read_file", path="lost+found/orphan.txt")
    assert "traversal" in await call_error(client, "read_file", path="notes/../../etc/passwd")
    assert "binary" in await call_error(client, "read_file", path="notes/foto.png")
    assert "folder" in await call_error(client, "read_file", path="notes")


async def test_get_file_info(client: Client) -> None:
    info = await call(client, "get_file_info", path="notes/kuliah.md")
    assert info["type"] == "file" and info["kind"] == "text" and info["mime_type"] == "text/markdown"
    assert info["ingest"] == {
        "eligible": True,
        "bank_id": "notes",
        "document_id": "drive:notes/kuliah.md",
        "status": "untracked",
    }
    doc = await call(client, "get_file_info", path="dokumen/surat.txt")
    assert doc["ingest"] == {"eligible": False}
    folder = await call(client, "get_file_info", path="notes")
    assert folder["type"] == "directory" and folder["children"] == 3


async def test_search_by_name(client: Client) -> None:
    data = await call(client, "search_files", query="KULIAH")
    paths = {r["path"] for r in data["results"]}
    assert paths == {"notes/kuliah.md"}
    assert all(r["match"] == "name" for r in data["results"])


async def test_search_content(client: Client) -> None:
    data = await call(client, "search_files", query="normalisasi", content=True)
    assert [(r["path"], r["match"], r["line"]) for r in data["results"]] == [
        ("notes/kuliah.md", "content", 2)
    ]
    assert "normalisasi" in data["results"][0]["snippet"]
    assert (await call(client, "search_files", query="normalisasi"))["count"] == 0


async def test_search_never_returns_hidden_files(client: Client) -> None:
    for query in ("secret", "orphan", "config.json"):
        data = await call(client, "search_files", query=query, content=True)
        assert all(".secret" not in r["path"] and "lost+found" not in r["path"] for r in data["results"])
        assert all(".obsidian" not in r["path"] for r in data["results"])
    assert "empty" in await call_error(client, "search_files", query="   ")


async def test_trigger_ingest_queues_only_eligible_files(client: Client, ingest: IngestService) -> None:
    data = await call(client, "trigger_ingest")
    assert data["queued"] == 3
    tracked = set(ingest.store.all_rows())
    assert tracked == {
        "notes/kuliah.md",
        "notes/sub/deep.txt",
        "projects/app-alpha/readme.md",
    }
    assert all(row.status == "pending" for row in ingest.store.all_rows().values())
    assert data["ingest_active"] is False and "inactive" in data["note"]


async def test_trigger_ingest_on_excluded_paths(client: Client, ingest: IngestService) -> None:
    for path in ("dokumen", "dokumen/surat.txt", "projects/personal", "projects/unknown-bank"):
        data = await call(client, "trigger_ingest", path=path)
        assert data["queued"] == 0
    assert ingest.store.all_rows() == {}
    assert "traversal" in await call_error(client, "trigger_ingest", path="../x")


async def test_ingest_status(client: Client) -> None:
    empty = await call(client, "ingest_status")
    assert (empty["synced"], empty["pending"], empty["error"]) == (0, 0, 0)
    assert empty["last_sync_at"] is None
    await call(client, "trigger_ingest", path="notes")
    status = await call(client, "ingest_status")
    assert status["pending"] == 2 and status["total_tracked"] == 2
    assert status["banks"] == {"notes": {"pending": 2}}
    assert status["project_banks"] == ["app-alpha", "app-delta", "quiz-gamma", "wiki-beta"]
