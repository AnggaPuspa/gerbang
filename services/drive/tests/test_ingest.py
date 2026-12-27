"""Auto-ingest worker: debounce, stability, SHA-256 dedupe, delete sync, backoff."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.hindsight import HindsightClient
from app.ingest import IngestService
from app.mapping import BankMapper
from app.paths import Drive
from app.state import StateStore
from tests.helpers import make_pdf, write
from tests.mock_hindsight import API_KEY, BASE_URL, MockHindsight

pytestmark = pytest.mark.anyio

DEBOUNCE = 30.0
MAPPED = {
    ("notes", "drive:notes/kuliah.md"),
    ("notes", "drive:notes/sub/deep.txt"),
    ("app-alpha", "drive:projects/app-alpha/readme.md"),
}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
async def env(active_settings: Settings, drive: Drive, store: StateStore, mapper: BankMapper):
    hs = MockHindsight()
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    client = HindsightClient(
        BASE_URL, API_KEY, max_retries=3, backoff_base=2.0, backoff_max=60.0,
        sleep=fake_sleep, transport=hs.transport,
    )
    clock = FakeClock()
    service = IngestService(active_settings, drive, store, mapper, client, clock=clock, sleep=fake_sleep)
    yield SimpleNamespace(
        svc=service, hs=hs, clock=clock, sleeps=sleeps, root=drive.root, store=store,
        settings=active_settings,
    )
    await client.aclose()


async def drain(env: SimpleNamespace) -> list[str]:
    outcomes: list[str] = []
    while (outcome := await env.svc.process_one()) is not None:
        outcomes.append(outcome)
        assert len(outcomes) < 100, "queue did not drain"
    return outcomes


async def sync_all(env: SimpleNamespace) -> None:
    env.svc.scan()
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["retained"] * 3
    env.hs.requests.clear()


def bump_mtime(path: Path, seconds: int = 10) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


async def test_scan_ingests_only_mapped_files(env: SimpleNamespace) -> None:
    write(env.root, "courses/_lms/makalah.pdf", make_pdf(["Halaman satu makalah", "Halaman dua"]))
    for rel in ("courses/_materi/bab1.md", "courses/datamining/t1.md", "courses/root.md"):
        write(env.root, rel, "tidak boleh masuk")
    result = env.svc.scan()
    assert result["queued"] == 4
    assert await drain(env) == []  # still inside the debounce window
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["retained"] * 4

    assert set(env.hs.documents) == MAPPED | {("courses", "drive:courses/_lms/makalah.pdf")}
    for (bank, _), item in env.hs.documents.items():
        assert item["tags"] == ["drive", bank]
        assert "seed" not in item["tags"]
    pdf = env.hs.documents[("courses", "drive:courses/_lms/makalah.pdf")]
    assert "Halaman satu makalah" in pdf["content"]
    assert pdf["metadata"]["path"] == "courses/_lms/makalah.pdf"
    assert all(json.loads(r.content)["async"] is True for r in env.hs.retains)
    banks_called = {r.url.raw_path.decode().split("/")[4] for r in env.hs.requests}
    assert banks_called == {"notes", "courses", "app-alpha"}

    status = env.svc.status()
    assert (status["synced"], status["pending"], status["error"]) == (4, 0, 0)
    assert status["last_sync_at"] is not None


async def test_unstable_file_waits_for_another_debounce(env: SimpleNamespace) -> None:
    path = write(env.root, "notes/draft.md", "versi 1")
    assert env.svc.enqueue_file("notes/draft.md")
    env.clock.advance(DEBOUNCE + 1)
    write(env.root, "notes/draft.md", "versi 1, masih diketik...")
    assert await env.svc.process_one() == "rescheduled"
    assert env.hs.requests == []
    assert await drain(env) == []
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "retained"
    assert env.hs.documents[("notes", "drive:notes/draft.md")]["content"] == path.read_text()


async def test_sha256_dedupe_skips_unchanged_content(env: SimpleNamespace) -> None:
    await sync_all(env)
    path = env.root / "notes" / "kuliah.md"
    bump_mtime(path)  # touched, same bytes
    assert env.svc.scan()["queued"] == 1
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["skipped"]
    assert env.hs.requests == []
    assert env.store.get("notes/kuliah.md").status == "synced"

    write(env.root, "notes/kuliah.md", "# Kuliah\nIsi baru.\n")
    assert env.svc.scan()["queued"] == 1
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["retained"]
    assert len(env.hs.retains) == 1
    assert env.hs.documents[("notes", "drive:notes/kuliah.md")]["content"].endswith("Isi baru.\n")


async def test_trigger_on_unchanged_files_makes_no_api_calls(env: SimpleNamespace) -> None:
    await sync_all(env)
    assert env.svc.trigger("")["queued"] == 3
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["skipped"] * 3
    assert env.hs.requests == []


async def test_delete_sync_after_file_removed(env: SimpleNamespace) -> None:
    await sync_all(env)
    (env.root / "notes" / "kuliah.md").unlink()
    assert env.svc.handle_removed("notes/kuliah.md") == 1
    assert env.store.get("notes/kuliah.md").status == "deleting"
    assert await drain(env) == []  # deletes are debounced too
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["deleted"]
    (request,) = env.hs.deletes
    assert request.url.raw_path == b"/v1/default/banks/notes/documents/drive%3Anotes%2Fkuliah.md"
    assert env.store.get("notes/kuliah.md") is None
    assert ("notes", "drive:notes/kuliah.md") not in env.hs.documents


async def test_scan_detects_deleted_folder(env: SimpleNamespace) -> None:
    await sync_all(env)
    shutil.rmtree(env.root / "notes" / "sub")
    assert env.svc.scan()["removed"] == 1
    env.clock.advance(DEBOUNCE + 1)
    assert (await drain(env)).count("deleted") == 1
    assert len(env.hs.deletes) == 1
    assert env.hs.deletes[0].url.raw_path.endswith(b"drive%3Anotes%2Fsub%2Fdeep.txt")


async def test_file_moved_out_of_mapped_folder_is_deleted(env: SimpleNamespace) -> None:
    await sync_all(env)
    os.replace(env.root / "notes" / "kuliah.md", env.root / "dokumen" / "kuliah.md")
    env.svc.handle_removed("notes/kuliah.md")
    env.svc.handle_changed("dokumen/kuliah.md", is_dir=False)
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["deleted"]
    assert env.hs.retains == []
    assert env.store.get("dokumen/kuliah.md") is None


async def test_never_synced_file_is_dropped_without_api_call(env: SimpleNamespace) -> None:
    write(env.root, "notes/tmp.md", "sementara")
    env.svc.enqueue_file("notes/tmp.md")
    (env.root / "notes" / "tmp.md").unlink()
    env.svc.handle_removed("notes/tmp.md")
    assert env.store.get("notes/tmp.md") is None
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == []
    assert env.hs.requests == []


async def test_atomic_save_with_same_content_makes_no_api_calls(env: SimpleNamespace) -> None:
    await sync_all(env)
    path = env.root / "notes" / "kuliah.md"
    content = path.read_bytes()
    path.unlink()
    env.svc.handle_removed("notes/kuliah.md")  # event arrives while the file is gone
    path.write_bytes(content)
    bump_mtime(path)
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "requeued"  # delete aborted: the file is back
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["skipped"]
    assert env.hs.requests == []
    assert env.store.get("notes/kuliah.md").status == "synced"


async def test_429_backoff_then_success(env: SimpleNamespace) -> None:
    env.hs.script = [(429, {"Retry-After": "5"}), 429]
    write(env.root, "notes/baru.md", "catatan baru")
    env.svc.enqueue_file("notes/baru.md")
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "retained"
    assert env.sleeps == [5.0, 4.0]
    assert len(env.hs.retains) == 3
    assert env.store.get("notes/baru.md").status == "synced"


async def test_persistent_5xx_schedules_a_later_retry(env: SimpleNamespace) -> None:
    env.hs.script = [503, 503, 503, 503]
    write(env.root, "notes/baru.md", "catatan baru")
    env.svc.enqueue_file("notes/baru.md")
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "retain_failed"
    row = env.store.get("notes/baru.md")
    assert row.status == "error" and "HTTP 503" in row.last_error
    assert row.not_before == pytest.approx(env.clock.now + env.settings.error_retry_seconds)
    assert env.svc.status()["recent_errors"][0]["path"] == "notes/baru.md"
    assert await drain(env) == []
    env.clock.advance(env.settings.error_retry_seconds + 1)
    assert await drain(env) == ["retained"]
    assert env.store.get("notes/baru.md").status == "synced"


async def test_rejected_payload_is_not_retried(env: SimpleNamespace) -> None:
    env.hs.script = [422]
    write(env.root, "notes/baru.md", "catatan baru")
    env.svc.enqueue_file("notes/baru.md")
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "retain_failed"
    row = env.store.get("notes/baru.md")
    assert row.status == "error" and row.not_before is None
    env.clock.advance(10 * env.settings.error_retry_seconds)
    assert await drain(env) == []
    env.svc.scan()  # queues the other sample files, but not the unchanged failed one
    row = env.store.get("notes/baru.md")
    assert row.status == "error" and row.not_before is None


async def test_failed_delete_is_retried(env: SimpleNamespace) -> None:
    await sync_all(env)
    (env.root / "notes" / "kuliah.md").unlink()
    env.svc.handle_removed("notes/kuliah.md")
    env.hs.script = [500, 500, 500, 500]
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "delete_failed"
    assert env.store.get("notes/kuliah.md").status == "deleting"
    env.clock.advance(env.settings.error_retry_seconds + 1)
    assert await drain(env) == ["deleted"]
    assert env.store.get("notes/kuliah.md") is None


async def test_unreadable_documents_become_errors(env: SimpleNamespace) -> None:
    write(env.root, "courses/_lms/rusak.pdf", b"%PDF-1.4 broken")
    write(env.root, "courses/_lms/scan.pdf", make_pdf([""]))
    env.svc.scan()
    env.clock.advance(DEBOUNCE + 1)
    outcomes = await drain(env)
    assert outcomes.count("extract_failed") == 2
    assert env.store.get("courses/_lms/scan.pdf").last_error == "no extractable text"
    assert env.store.get("courses/_lms/rusak.pdf").status == "error"


async def test_oversized_files_are_not_ingested(env: SimpleNamespace) -> None:
    limit = env.settings.max_extract_bytes
    write(env.root, "notes/besar.txt", "x" * (limit + 1))
    env.svc.enqueue_file("notes/besar.txt")
    env.clock.advance(DEBOUNCE + 1)
    assert await env.svc.process_one() == "extract_failed"
    assert "MAX_EXTRACT_MB" in env.store.get("notes/besar.txt").last_error


async def test_empty_or_unmounted_drive_never_triggers_mass_delete(env: SimpleNamespace) -> None:
    await sync_all(env)
    for child in env.root.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    result = env.svc.scan()
    assert result["skipped"] is True
    assert all(row.status == "synced" for row in env.store.all_rows().values())


async def test_excluded_folders_are_never_queued(env: SimpleNamespace) -> None:
    for rel in ("dokumen/baru.md", "projects/personal/baru.md", "personal/baru.md"):
        write(env.root, rel, "jangan di-ingest")
        assert env.svc.handle_changed(rel, is_dir=False) == 0
    assert env.svc.handle_changed("dokumen", is_dir=True) == 0
    assert env.svc.trigger("projects/personal")["queued"] == 0
    assert env.store.all_rows() == {}


async def test_event_during_processing_keeps_newer_state(env: SimpleNamespace) -> None:
    write(env.root, "notes/baru.md", "v1")
    env.svc.enqueue_file("notes/baru.md")
    env.clock.advance(DEBOUNCE + 1)
    original_retain = env.svc.client.retain

    async def retain_and_edit(**kwargs):
        result = await original_retain(**kwargs)
        write(env.root, "notes/baru.md", "v2 ditulis saat upload")
        env.clock.advance(1)
        env.svc.enqueue_file("notes/baru.md")
        return result

    env.svc.client.retain = retain_and_edit
    assert await env.svc.process_one() == "retained"
    env.svc.client.retain = original_retain
    row = env.store.get("notes/baru.md")
    assert row.status == "pending" and row.sha256 is not None
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["retained"]
    assert env.hs.documents[("notes", "drive:notes/baru.md")]["content"] == "v2 ditulis saat upload"


# -- scope: courses/_lms only, INGEST_EXCLUDE_PATHS, no delete on rule changes ----------

OLD_ROWS = ("courses/_materi/bab1.md", "courses/datamining/t1.md", "courses/root.md")


def seed_old_synced_rows(env: SimpleNamespace) -> None:
    """State left behind by an older version that ingested all of courses/**."""
    for rel in OLD_ROWS:
        path = write(env.root, rel, "dulu masuk")
        st = path.stat()
        env.store.enqueue(rel, "courses", "drive:" + rel, st.st_size, st.st_mtime_ns, env.clock(), 0)
        row = env.store.get(rel)
        env.store.mark_synced(rel, "abc123", env.clock(), row.queued_at)


async def test_rows_of_now_excluded_existing_files_are_kept(env: SimpleNamespace) -> None:
    seed_old_synced_rows(env)
    write(env.root, "courses/_lms/jadwal.md", "jadwal")
    result = env.svc.scan()  # what happens on startup after the rules changed
    assert result["removed"] == 0
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["retained"] * 4  # 3 notes/projects files + _lms; nothing else
    assert env.hs.deletes == []
    for rel in OLD_ROWS:
        row = env.store.get(rel)
        assert row.status == "synced" and row.sha256 == "abc123"
    # events and trigger never touch them either
    assert env.svc.handle_removed("courses/_materi") == 0
    assert env.svc.handle_changed("courses", is_dir=True) == 0  # _lms file is unchanged
    assert env.svc.trigger("courses/_materi")["queued"] == 0
    env.clock.advance(DEBOUNCE + 1)
    await drain(env)
    assert env.hs.deletes == []
    assert all(env.store.get(rel).status == "synced" for rel in OLD_ROWS)


async def test_pending_row_of_now_excluded_file_is_settled_without_delete(env: SimpleNamespace) -> None:
    seed_old_synced_rows(env)
    rel = OLD_ROWS[0]
    env.store.enqueue(rel, "courses", "drive:" + rel, 1, 1, env.clock(), 0)  # pending again
    env.clock.advance(1)
    assert await drain(env) == ["excluded"]
    assert env.store.get(rel).status == "synced"
    assert env.hs.requests == []


async def test_really_deleted_excluded_file_is_still_deleted(env: SimpleNamespace) -> None:
    seed_old_synced_rows(env)
    (env.root / "courses" / "datamining" / "t1.md").unlink()
    assert env.svc.scan()["removed"] == 1
    env.clock.advance(DEBOUNCE + 1)
    assert (await drain(env)).count("deleted") == 1
    assert len(env.hs.deletes) == 1
    assert env.hs.deletes[0].url.raw_path.endswith(b"drive%3Acourses%2Fdatamining%2Ft1.md")
    assert env.store.get("courses/datamining/t1.md") is None
    assert env.store.get("courses/root.md") is not None


async def test_lms_delete_sync_still_works(env: SimpleNamespace) -> None:
    write(env.root, "courses/_lms/jadwal.md", "jadwal")
    env.svc.scan()
    env.clock.advance(DEBOUNCE + 1)
    await drain(env)
    assert ("courses", "drive:courses/_lms/jadwal.md") in env.hs.documents
    (env.root / "courses" / "_lms" / "jadwal.md").unlink()
    env.svc.scan()
    env.clock.advance(DEBOUNCE + 1)
    assert await drain(env) == ["deleted"]
    assert ("courses", "drive:courses/_lms/jadwal.md") not in env.hs.documents


async def test_exclude_paths_end_to_end(
    active_settings: Settings, drive: Drive, store: StateStore
) -> None:
    from dataclasses import replace

    settings = replace(active_settings, exclude_paths=("notes/sub", "projects/app-alpha"))
    hs = MockHindsight()

    async def no_sleep(_: float) -> None:
        return None

    client = HindsightClient(
        BASE_URL, API_KEY, max_retries=1, backoff_base=1.0, backoff_max=1.0,
        sleep=no_sleep, transport=hs.transport,
    )
    clock = FakeClock()
    svc = IngestService(
        settings, drive, store, BankMapper(settings.project_banks, settings.exclude_paths),
        client, clock=clock, sleep=no_sleep,
    )
    write(drive.root, "notes/sub-old/x.md", "bukan prefix yang sama")
    assert svc.scan()["queued"] == 2  # notes/kuliah.md and notes/sub-old/x.md
    clock.advance(DEBOUNCE + 1)
    while await svc.process_one() is not None:
        pass
    assert set(hs.documents) == {
        ("notes", "drive:notes/kuliah.md"),
        ("notes", "drive:notes/sub-old/x.md"),
    }
    assert svc.trigger("notes/sub")["queued"] == 0
    assert "INGEST_EXCLUDE_PATHS" in svc.trigger("notes/sub/deep.txt")["note"]
    assert svc.handle_changed("projects/app-alpha", is_dir=True) == 0
    await client.aclose()


async def test_scan_does_not_walk_excluded_trees(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    write(env.root, "courses/_lms/a.md", "a")
    visited: list[str] = []
    original = env.svc.drive.list_dir

    def spy(rel: str, path: Path):
        visited.append(rel)
        return original(rel, path)

    monkeypatch.setattr(env.svc.drive, "list_dir", spy)
    env.svc.scan()
    assert not any(v.startswith("courses/_materi") or v.startswith("courses/datamining") for v in visited)
    assert "courses/_lms" in visited
