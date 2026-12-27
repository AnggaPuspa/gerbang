"""watchdog handler (synthetic events) and a full app run against the mock API."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from watchdog.events import (
    DirCreatedEvent,
    DirMovedEvent,
    FileClosedEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
)

from app.config import Settings
from app.ingest import IngestService
from app.main import create_app
from app.watcher import DriveEventHandler
from tests.helpers import write
from tests.mock_hindsight import MockHindsight


@pytest.fixture
def handler(ingest: IngestService) -> DriveEventHandler:
    return DriveEventHandler(ingest)


def p(root: Path, rel: str) -> str:
    return str(root.joinpath(*rel.split("/")))


def test_created_and_modified_files_are_queued(handler: DriveEventHandler, ingest: IngestService) -> None:
    root = ingest.drive.root
    handler.dispatch(FileCreatedEvent(p(root, "notes/kuliah.md")))
    assert ingest.store.get("notes/kuliah.md").status == "pending"
    write(root, "courses/_lms/baru.txt", "baru")
    handler.dispatch(FileModifiedEvent(p(root, "courses/_lms/baru.txt")))
    handler.dispatch(FileClosedEvent(p(root, "courses/_lms/baru.txt")))
    assert ingest.store.get("courses/_lms/baru.txt").status == "pending"


def test_ignored_events_and_paths(handler: DriveEventHandler, ingest: IngestService) -> None:
    root = ingest.drive.root
    handler.dispatch(FileOpenedEvent(p(root, "notes/kuliah.md")))
    handler.dispatch(FileCreatedEvent(p(root, "notes/.obsidian/config.json")))
    handler.dispatch(FileCreatedEvent(p(root, "dokumen/surat.txt")))
    handler.dispatch(FileCreatedEvent(p(root, "lost+found/orphan.txt")))
    handler.dispatch(FileCreatedEvent(str(root.parent / "outside.md")))
    assert ingest.store.all_rows() == {}


def test_moved_in_folder_is_walked(handler: DriveEventHandler, ingest: IngestService) -> None:
    root = ingest.drive.root
    write(root, "notes/import/a.md", "a")
    write(root, "notes/import/b/c.txt", "c")
    handler.dispatch(DirMovedEvent(p(root, "dokumen/import"), p(root, "notes/import")))
    assert {"notes/import/a.md", "notes/import/b/c.txt"} <= set(ingest.store.all_rows())
    handler.dispatch(DirCreatedEvent(p(root, "projects/app-alpha")))
    assert ingest.store.get("projects/app-alpha/readme.md") is not None


def test_deleted_and_moved_files_schedule_delete_sync(handler: DriveEventHandler, ingest: IngestService) -> None:
    root = ingest.drive.root
    ingest.enqueue_file("notes/kuliah.md")
    row = ingest.store.get("notes/kuliah.md")
    ingest.store.mark_synced("notes/kuliah.md", "abc", time.time(), row.queued_at)
    (root / "notes" / "kuliah.md").replace(root / "dokumen" / "kuliah.md")
    handler.dispatch(FileMovedEvent(p(root, "notes/kuliah.md"), p(root, "dokumen/kuliah.md")))
    assert ingest.store.get("notes/kuliah.md").status == "deleting"
    assert ingest.store.get("dokumen/kuliah.md") is None

    ingest.enqueue_file("notes/sub/deep.txt")  # never synced
    (root / "notes" / "sub" / "deep.txt").unlink()
    handler.dispatch(FileDeletedEvent(p(root, "notes/sub/deep.txt")))
    assert ingest.store.get("notes/sub/deep.txt") is None


def wait_for(predicate, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_full_app_ingests_watches_and_deletes(active_settings: Settings) -> None:
    """Real lifespan, real watchdog observer, mock Hindsight API."""
    settings = replace(
        active_settings, debounce_seconds=0.2, request_interval_seconds=0, scan_interval_seconds=3600
    )
    hs = MockHindsight()
    app = create_app(settings, hindsight_transport=hs.transport)
    root = settings.drive_root
    with TestClient(app) as client:
        wait_for(lambda: len(hs.documents) == 3)
        status = app.app.state.ingest.status()
        assert status["worker_running"] and status["synced"] == 3

        write(root, "notes/live.md", "ditulis saat server jalan")
        wait_for(lambda: ("notes", "drive:notes/live.md") in hs.documents)

        (root / "notes" / "live.md").unlink()
        wait_for(lambda: ("notes", "drive:notes/live.md") not in hs.documents)
        assert client.get("/health").json() == {"status": "ok"}
    assert app.app.state.ingest.worker_running is False
