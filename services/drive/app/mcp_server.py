"""MCP tools for live access to Gerbang Drive: read-only by default, optional write tools."""

from __future__ import annotations

import errno
import logging
import mimetypes
import time
from collections.abc import Callable
from functools import wraps
from typing import Any, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from app import __version__, lms
from app.extract import ExtractionError, detect_kind, read_slice
from app.ingest import IngestService
from app.lms_live.tools import LIVE_INSTRUCTIONS, register_live_tools
from app.lms_live.tools_common import LiveContext
from app.paths import Drive, DriveNotFound, DrivePathError, iso_time
from app.preview.files import PreviewError
from app.preview.service import PreviewService, log_path
from app.tz import ZONE_NAME
from app.writer import DriveWriter

LMS_LIMIT_MAX = 200
LIST_LIMIT_MAX = 1000
SEARCH_LIMIT_MAX = 200
READ_MAX_CHARS_MAX = 100_000
SEARCH_MAX_ENTRIES = 50_000
CONTENT_SEARCH_MAX_BYTES = 2 * 1024 * 1024
SNIPPET_CHARS = 200
EXTRA_MIME = {".md": "text/markdown", ".markdown": "text/markdown"}


def _guess_mime(name: str) -> str:
    """MIME type by file name. Markdown is explicit because system mime tables often lack it."""
    suffix = name[name.rfind("."):].lower() if "." in name else ""
    return EXTRA_MIME.get(suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream"

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

INSTRUCTIONS = (
    "Read-only access to Gerbang Drive. Paths are relative to the drive root, e.g. "
    "'notes/kuliah.md'. Start with list_files('') to see the top-level folders. "
    "read_file extracts text from PDF and DOCX. Hidden files are never shown and "
    "nothing on the drive can be modified."
)

WRITE_INSTRUCTIONS = (
    " Write mode is ENABLED: write_file, append_file, create_folder, move_path and delete_path "
    "change the drive. Nothing is overwritten, replaced or deleted unless you pass the explicit "
    "parameter. Only text files can be written, but move_path and delete_path work on any file "
    "type (PDF, DOCX, images, not only .md/.txt). delete_path is permanent (no trash, no undo), "
    "removes one file or one empty folder, and the Hindsight document of a deleted or moved-away "
    "file is removed afterwards. the LMS sync folder and internal database files are protected."
)

PREVIEW_INSTRUCTIONS = (
    " create_preview_link(path) returns a temporary public HTTPS link that opens a supported "
    "file (PDF, Markdown, images, text and code, CSV, DOCX, XLSX) in a viewer, without Bearer auth. "
    "The link expires and is bound to that one file; share it only with the user."
)

audit = logging.getLogger("bridge.audit")

F = TypeVar("F", bound=Callable[..., Any])


def _tool_errors(fn: F) -> F:
    """Turn path and extraction errors into ToolErrors with a clean message."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except DriveNotFound as exc:
            raise ToolError(str(exc) or "path not found") from None
        except (DrivePathError, ExtractionError) as exc:
            raise ToolError(str(exc)) from None
        except PermissionError:
            raise ToolError("permission denied") from None
        except IsADirectoryError:
            raise ToolError("path is a directory, not a file") from None
        except FileNotFoundError:
            raise ToolError("path not found") from None
        except OSError as exc:
            if exc.errno == errno.EROFS:
                raise ToolError(
                    "the drive is mounted read-only; mount /drive as rw to use write tools"
                ) from None
            raise ToolError(f"cannot access path: {exc.strerror or 'I/O error'}") from None

    return wrapper  # type: ignore[return-value]


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


SNAPSHOT_TOOLS = ("lms_jadwal", "lms_tugas", "lms_cari_materi", "lms_status")


def build_mcp_server(
    drive: Drive,
    ingest: IngestService,
    max_extract_bytes: int,
    clock: Callable[[], float] = time.time,
    writer: DriveWriter | None = None,
    preview: PreviewService | None = None,
    live: LiveContext | None = None,
    live_grades: bool = False,
    lms_snapshot: bool = True,
) -> MCPServer:
    """Build the MCP server.

    The write tools exist only when a ``writer`` is given, ``create_preview_link`` only
    when a ``preview`` service is given, the live LMS tools only when a ``live`` context is
    given (``lms_nilai`` additionally needs ``live_grades``). The snapshot tools
    (``lms_jadwal``, ``lms_tugas``, ``lms_cari_materi``, ``lms_status``) are removed unless
    ``lms_snapshot`` is true (LMS_ENABLED).
    """
    instructions = INSTRUCTIONS if writer is None else _write_instructions(writer)
    mcp = MCPServer(
        "gerbang-drive",
        title="Gerbang Drive",
        version=__version__,
        instructions=instructions
        + (PREVIEW_INSTRUCTIONS if preview is not None else "")
        + (LIVE_INSTRUCTIONS if live is not None else ""),
    )
    if preview is not None:
        _register_preview_tool(mcp, preview)

    @mcp.tool(annotations=READ_ONLY)
    @_tool_errors
    def list_files(path: str = "", recursive: bool = False, limit: int = 200) -> dict[str, Any]:
        """List files and folders in a Drive folder.

        Args:
            path: Folder relative to the drive root. Empty string means the root.
            recursive: Also list everything below sub-folders.
            limit: Maximum number of entries to return (1-1000).
        """
        limit = _clamp(limit, 1, LIST_LIMIT_MAX)
        rel, real = drive.resolve(path)
        if not real.is_dir():
            raise ToolError(f"not a folder: {rel}")
        source = drive.walk(rel, real) if recursive else iter(drive.list_dir(rel, real))
        entries: list[dict[str, Any]] = []
        truncated = False
        for entry in source:
            if len(entries) >= limit:
                truncated = True
                break
            entries.append(entry.to_dict())
        return {"path": rel or "/", "entries": entries, "count": len(entries), "truncated": truncated}

    @mcp.tool(annotations=READ_ONLY)
    @_tool_errors
    def get_file_info(path: str) -> dict[str, Any]:
        """Get metadata of one file or folder, including its auto-ingest status."""
        rel, real = drive.resolve(path)
        entry = drive.entry(rel, real)
        info = entry.to_dict()
        info["path"] = rel or "/"
        if entry.is_dir:
            info["children"] = len(drive.list_dir(rel, real))
            return info
        info["extension"] = real.suffix.lower()
        info["mime_type"] = _guess_mime(real.name)
        try:
            info["kind"] = detect_kind(real)
        except ExtractionError:
            info["kind"] = "unknown"
        target = ingest.mapper.target_for(rel)
        ingest_info: dict[str, Any] = {"eligible": target is not None}
        if target is not None:
            ingest_info.update(bank_id=target.bank_id, document_id=target.document_id)
            row = ingest.store.get(rel)
            ingest_info["status"] = row.status if row else "untracked"
            if row and row.synced_at:
                ingest_info["synced_at"] = iso_time(row.synced_at)
            if row and row.last_error:
                ingest_info["last_error"] = row.last_error
        info["ingest"] = ingest_info
        return info

    @mcp.tool(annotations=READ_ONLY)
    @_tool_errors
    def read_file(path: str, offset: int = 0, max_chars: int = 20000) -> dict[str, Any]:
        """Read the text of a file.

        Text, Markdown, code, JSON and YAML are read as UTF-8. PDF and DOCX are
        converted to plain text. Use offset and next_offset to page through long files.

        Args:
            path: File relative to the drive root.
            offset: Number of characters to skip.
            max_chars: Maximum number of characters to return (1-100000).
        """
        offset = max(0, offset)
        max_chars = _clamp(max_chars, 1, READ_MAX_CHARS_MAX)
        rel, real = drive.resolve(path)
        if real.is_dir():
            raise ToolError(f"path is a folder, use list_files: {rel}")
        kind, text, truncated = read_slice(real, offset, max_chars, max_extract_bytes)
        result: dict[str, Any] = {
            "path": rel,
            "kind": kind,
            "offset": offset,
            "chars": len(text),
            "truncated": truncated,
            "content": text,
        }
        if truncated:
            result["next_offset"] = offset + len(text)
        return result

    @mcp.tool(annotations=READ_ONLY)
    @_tool_errors
    def search_files(
        query: str, path: str = "", content: bool = False, limit: int = 50
    ) -> dict[str, Any]:
        """Search files and folders by name (case-insensitive), optionally inside text files.

        Args:
            query: Text to look for.
            path: Folder to search in. Empty string means the whole drive.
            content: Also search inside text files (UTF-8, up to 2 MB each). PDF and DOCX
                are matched by name only.
            limit: Maximum number of results (1-200).
        """
        needle = query.strip().casefold()
        if not needle:
            raise ToolError("query must not be empty")
        limit = _clamp(limit, 1, SEARCH_LIMIT_MAX)
        rel, real = drive.resolve(path)
        if not real.is_dir():
            raise ToolError(f"not a folder: {rel}")
        results: list[dict[str, Any]] = []
        scanned = 0
        truncated = False
        for entry in drive.walk(rel, real):
            scanned += 1
            if scanned > SEARCH_MAX_ENTRIES:
                truncated = True
                break
            if needle in entry.name.casefold():
                hit = entry.to_dict()
                hit["match"] = "name"
                results.append(hit)
            elif content and not entry.is_dir and entry.size <= CONTENT_SEARCH_MAX_BYTES:
                hit = _content_hit(drive, entry.rel, needle)
                if hit is not None:
                    results.append({**entry.to_dict(), "match": "content", **hit})
            if len(results) >= limit:
                truncated = True
                break
        return {
            "query": query,
            "path": rel or "/",
            "results": results,
            "count": len(results),
            "truncated": truncated,
        }

    @mcp.tool(annotations=READ_ONLY)
    def ingest_status() -> dict[str, Any]:
        """Summary of the Drive -> Hindsight auto-ingest: synced, pending, error, last sync."""
        return ingest.status()

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
    )
    @_tool_errors
    def trigger_ingest(path: str = "") -> dict[str, Any]:
        """Re-queue eligible files at or below a path for auto-ingest into Hindsight.

        Drive files are never modified. Files whose content hash has not changed are
        skipped without calling Hindsight.

        Args:
            path: File or folder relative to the drive root. Empty string means everything.
        """
        return ingest.trigger(path)

    # -- LMS tools: read courses/_lms/snapshot.json written by the bot -----------

    @mcp.tool(annotations=READ_ONLY)
    def lms_jadwal(hari: str = "hari ini") -> dict[str, Any]:
        """Jadwal kuliah dari LMS (zona waktu server).

        Args:
            hari: "hari ini", "besok", "minggu" atau "minggu ini" (satu minggu penuh), atau nama hari
                (senin..sabtu; untuk hari Minggu tulis "hari minggu").
        """
        now = clock()
        try:
            days, label = lms.parse_day(hari, now)
        except ValueError as exc:
            return {"status": "invalid", "message": str(exc)}
        snap = lms.load_snapshot(drive, now)
        out = snap.envelope()
        if snap.data is None:
            return out
        items = lms.schedule_for(snap.data, days)
        out.update(hari=label, timezone=ZONE_NAME, count=len(items), schedule=items)
        if not items:
            out["info"] = f"Tidak ada jadwal kuliah untuk {label}."
        return out

    @mcp.tool(annotations=READ_ONLY)
    def lms_tugas(filter: str = "pending", limit: int = 50) -> dict[str, Any]:
        """Tugas LMS yang belum dikumpulkan, urut dari deadline terdekat.

        Args:
            filter: "pending" (deadline belum lewat) atau "semua" (termasuk yang sudah lewat
                tapi belum dikumpulkan).
            limit: Jumlah maksimum hasil (1-200).
        """
        mode = lms.fold(filter).strip()
        if mode not in ("pending", "semua", "all"):
            return {"status": "invalid", "message": 'filter harus "pending" atau "semua".'}
        limit = _clamp(limit, 1, LMS_LIMIT_MAX)
        now = clock()
        snap = lms.load_snapshot(drive, now)
        out = snap.envelope()
        if snap.data is None:
            return out
        items = lms.assignments_for(snap.data, now, only_pending=mode == "pending")
        out.update(
            filter="pending" if mode == "pending" else "semua",
            timezone=ZONE_NAME,
            total=len(items),
            count=min(len(items), limit),
            truncated=len(items) > limit,
            assignments=items[:limit],
        )
        if not items:
            out["info"] = "Tidak ada tugas yang belum dikumpulkan."
        return out

    @mcp.tool(annotations=READ_ONLY)
    def lms_cari_materi(q: str, limit: int = 20) -> dict[str, Any]:
        """Cari materi kuliah di LMS berdasarkan nama, nama file, mata kuliah atau bab.

        Semua kata harus cocok, tanpa membedakan huruf besar/kecil dan aksen. Hanya metadata
        yang dikembalikan, bukan isi file.

        Args:
            q: Kata kunci.
            limit: Jumlah maksimum hasil (1-200).
        """
        if not q.strip():
            return {"status": "invalid", "message": "q tidak boleh kosong."}
        limit = _clamp(limit, 1, LMS_LIMIT_MAX)
        snap = lms.load_snapshot(drive, clock())
        out = snap.envelope()
        if snap.data is None:
            return out
        hits, truncated = lms.search_materials(snap.data, q, limit)
        out.update(query=q, count=len(hits), truncated=truncated, materials=hits)
        if not hits:
            out["info"] = "Tidak ada materi yang cocok."
        return out

    @mcp.tool(annotations=READ_ONLY)
    def lms_status() -> dict[str, Any]:
        """Status snapshot LMS: ada atau tidak, umur, jumlah data, dan apakah sudah usang."""
        now = clock()
        snap = lms.load_snapshot(drive, now)
        out = snap.envelope()
        out["path"] = lms.SNAPSHOT_PATH
        out["stale_after_hours"] = lms.STALE_AFTER_SECONDS // 3600
        if snap.age_seconds is not None:
            out["age_minutes"] = int(snap.age_seconds // 60)
        if snap.data is not None:
            out["counts"] = lms.counts(snap.data)
            out["schema_version"] = snap.data.get("schema_version")
        return out

    if not lms_snapshot:
        for name in SNAPSHOT_TOOLS:
            mcp.remove_tool(name)
    if live is not None:
        register_live_tools(mcp, live, drive, live_grades)
    if writer is not None:
        _register_write_tools(mcp, writer)
    return mcp


# Not read-only: it mints a link that lets anyone holding it read the file for a while.
PREVIEW_LINK = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


def _register_preview_tool(mcp: MCPServer, preview: PreviewService) -> None:
    @mcp.tool(annotations=PREVIEW_LINK)
    @_tool_errors
    def create_preview_link(path: str) -> dict[str, Any]:
        """Create a temporary public preview link for one file.

        Returns a signed HTTPS URL (valid for a limited time, bound to this one file) that
        opens the file in a viewer without any login. Supported: .pdf .md .png .jpg .jpeg
        .webp .gif .svg .txt .json .yaml .yml .py .ts .js .sql .log .csv .docx .xlsx.

        Args:
            path: File relative to the drive root, e.g. 'dokumen/laporan.pdf'.
        """
        try:
            return preview.create_link(path)
        except (PreviewError, DrivePathError) as exc:
            audit.info("preview_link status=rejected path=%s", log_path(path))
            if isinstance(exc, PreviewError):
                raise ToolError(str(exc)) from None
            raise


def _audit(tool: str, result: dict[str, Any]) -> None:
    """One log line per change (never the content)."""
    audit.info(
        "%s status=%s path=%s from=%s size=%s",
        tool, result.get("status"), result.get("path"), result.get("from"), result.get("size"),
    )


def _write_instructions(writer: DriveWriter) -> str:
    base = INSTRUCTIONS.replace("Read-only access", "Access").replace(
        " Hidden files are never shown and nothing on the drive can be modified.",
        " Hidden files are never shown.",
    )
    limits = (
        f" Writable extensions: {', '.join(writer.extensions)}. Limits: {writer.max_bytes} bytes "
        f"per write, {writer.max_file_bytes} bytes per file after append."
    )
    return base + WRITE_INSTRUCTIONS + limits


def _register_write_tools(mcp: MCPServer, writer: DriveWriter) -> None:
    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
        )
    )
    @_tool_errors
    def write_file(path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
        """Create a text/Markdown file, creating missing parent folders.

        SAFE BY DEFAULT: fails if the file already exists. With overwrite=true the whole
        content of an existing file is replaced (DESTRUCTIVE, the old text is not kept).
        The write is atomic: readers see the old or the new file, never a partial one.

        Args:
            path: File path relative to the drive root, e.g. 'notes/2025/ide.md'.
            content: UTF-8 text, within the per-write size limit given in the server instructions.
            overwrite: Replace the file if it exists. Default false.
        """
        result = writer.write_file(path, content, overwrite)
        _audit("write_file", result)
        return result

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
        )
    )
    @_tool_errors
    def append_file(
        path: str, content: str, create_if_missing: bool = False, ensure_newline: bool = True
    ) -> dict[str, Any]:
        """Append text to the end of an existing text/Markdown file. Existing text is kept.

        Not idempotent: calling it twice appends twice. Fails if the file does not exist
        unless create_if_missing=true. The resulting file may not exceed the per-file size limit.

        Args:
            path: File path relative to the drive root. Only the extensions listed in the server instructions.
            content: UTF-8 text to add, within the per-write size limit.
            create_if_missing: Create the file when it does not exist.
            ensure_newline: Add a line break first if the file does not end with one.
        """
        result = writer.append_file(path, content, create_if_missing, ensure_newline)
        _audit("append_file", result)
        return result

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
    )
    @_tool_errors
    def create_folder(path: str) -> dict[str, Any]:
        """Create a folder, including missing parent folders. Status 'exists' if it is already there.

        Args:
            path: Folder path relative to the drive root.
        """
        result = writer.create_folder(path)
        _audit("create_folder", result)
        return result

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
        )
    )
    @_tool_errors
    def move_path(source: str, destination: str, overwrite: bool = False) -> dict[str, Any]:
        """Move or rename one file or folder inside the drive. Missing parent folders are created.

        The source disappears from its old location (DESTRUCTIVE for anything that points at it,
        and files moved out of an auto-ingested folder are removed from Hindsight). Fails if the
        destination exists; overwrite=true replaces an existing FILE with a file, never a folder.
        Protected areas (courses/_lms, database files) and folders containing them are refused.
        Works on ANY file type, not only .md/.txt (the write allowlist applies only to new content).

        Args:
            source: Existing file or folder, relative to the drive root.
            destination: New path (the full new name, not a target folder).
            overwrite: Replace an existing destination file. Default false.
        """
        result = writer.move(source, destination, overwrite)
        _audit("move_path", result)
        return result

    @mcp.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
        )
    )
    @_tool_errors
    def delete_path(path: str) -> dict[str, Any]:
        """Permanently delete ONE file or ONE EMPTY folder. There is no trash and no undo.

        Folders that contain anything are refused (no recursive delete). Protected areas
        are refused. Works on ANY file type, not only .md/.txt. Deletion is permanent, and deleting an auto-ingested file is followed by removal of its document from Hindsight.

        Args:
            path: File or empty folder relative to the drive root.
        """
        result = writer.delete(path)
        _audit("delete_path", result)
        return result


def _content_hit(drive: Drive, rel: str, needle: str) -> dict[str, Any] | None:
    path = drive.abs_path(rel)
    try:
        if detect_kind(path) != "text":
            return None
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for number, line in enumerate(fh, start=1):
                index = line.casefold().find(needle)
                if index >= 0:
                    start = max(0, index - SNIPPET_CHARS // 2)
                    snippet = line[start : start + SNIPPET_CHARS].strip()
                    return {"line": number, "snippet": snippet}
    except (OSError, ExtractionError):
        return None
    return None
