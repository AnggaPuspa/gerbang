"""Phase 4: course materials. Track items in a ledger, search them, optionally download.

Tracking is metadata only and always on while LMS is enabled. Downloading is
opt-in (``LMS_MATERI_DOWNLOAD_ENABLED``) and limited to items that appeared
after the first (baseline) run. Files go to ``LMS_MATERI_DIR``, a separate
writable mount, as ``<matkul-slug>/<name>-<module id>.<ext>``. Safeguards:
LMS host only, size cap, extension allowlist (only formats Drive-MCP ingests),
safe file names, atomic no-follow writes, a per-run cap and bounded retries.
"""

from __future__ import annotations

import logging
import contextlib
import os
import re
import secrets
from dataclasses import dataclass
from typing import Sequence

from app.lms.client import LmsError, LmsTokenError, MoodleClient, same_origin
from app.lms.config import LmsConfig
from app.lms.course_names import clean_course_name, course_slug
from app.lms.models import Course
from app.lms.parse import normalize, parse_contents
from app.lms.store import LmsStore
from app.security import UnsafePathError, open_nofollow, safe_path

logger = logging.getLogger(__name__)

BASELINE_KEY = "materi_baseline_done"
ALLOWED_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".md"})
MAX_ATTEMPTS = 3
MAX_NAME_CHARS = 80
_SLUG_RE = re.compile(r"[^a-z0-9]+")

DONE = "done"
SKIPPED = "skipped"
FAILED = "failed"


@dataclass(frozen=True)
class MaterialSyncResult:
    tracked: int = 0
    new: int = 0
    downloaded: int = 0
    failed: int = 0


def slugify(text: str, fallback: str = "materi") -> str:
    slug = _SLUG_RE.sub("-", normalize(text)).strip("-")[:MAX_NAME_CHARS].strip("-")
    return slug or fallback


def course_dir(course_name: str) -> str:
    """Folder name of a course in ``_materi``: clean name without class label or semester."""
    clean = clean_course_name(course_name)
    return (course_slug(clean) if clean else "") or slugify(course_name, "matkul")


def target_rel_path(course_name: str, file_name: str, module_id: str) -> str | None:
    """Safe relative path ``<matkul>/<name>-<module id><ext>`` or None if not allowed."""
    stem, ext = os.path.splitext(os.path.basename(file_name.replace("\\", "/")))
    ext = ext.lower()
    if ext not in ALLOWED_EXTENSIONS:
        return None
    return f"{course_dir(course_name)}/{slugify(stem)}-{slugify(module_id, 'x')}{ext}"


@contextlib.contextmanager
def atomic_writer(root: str, rel: str):
    """Atomic, no-follow binary write under ``root`` (the root must already exist).

    Yields ``(file object, final path)``. The data goes to a temp file that is
    renamed on success and removed on any error, so large files never sit in memory.
    """
    if not os.path.isdir(root):
        raise FileNotFoundError("materi dir missing")
    final = safe_path(root, rel)
    directory, name = os.path.split(final)
    parent_rel = os.path.dirname(rel)
    os.makedirs(safe_path(root, parent_rel), exist_ok=True)
    safe_path(root, parent_rel)
    tmp = os.path.join(directory, f".{name}.{secrets.token_hex(8)}.tmp")
    fd = open_nofollow(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            yield fh, final
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_bytes_atomic(root: str, rel: str, data: bytes) -> str:
    """Atomic, no-follow binary write of in-memory ``data`` under ``root``."""
    with atomic_writer(root, rel) as (fh, final):
        fh.write(data)
    return final


async def sync_materials(
    client: MoodleClient,
    store: LmsStore,
    courses: Sequence[Course],
    config: LmsConfig,
    now_ts: int,
) -> MaterialSyncResult:
    """Fetch contents per course (sequentially), update the ledger, then download.

    Token errors propagate (the caller pauses syncing). A course whose contents
    cannot be read is skipped so one bad course never blocks the rest.
    """
    baseline = store.get_state(BASELINE_KEY) is None
    tracked = new = 0
    complete = True
    for course in courses:
        try:
            sections = await client.course_contents(course.id)
        except LmsTokenError:
            raise
        except LmsError as exc:
            complete = False
            logger.warning("lms contents skipped: %s", type(exc).__name__)
            continue
        items = parse_contents(course, sections)
        tracked += len(items)
        new += len(store.upsert_materials(items, now_ts, baseline=baseline))
    if baseline and complete:
        store.set_state(BASELINE_KEY, "1")
    result = MaterialSyncResult(tracked=tracked, new=0 if baseline else new)
    if config.materi_download_enabled and not baseline:
        downloaded, failed = await download_pending(client, store, config)
        result = MaterialSyncResult(tracked, result.new, downloaded, failed)
    return result


async def download_pending(
    client: MoodleClient, store: LmsStore, config: LmsConfig
) -> tuple[int, int]:
    """Download up to ``materi_max_per_run`` new files. Returns (downloaded, failed)."""
    max_bytes = config.materi_max_mb * 1024 * 1024
    downloaded = failed = 0
    for row in store.pending_downloads(MAX_ATTEMPTS, config.materi_max_per_run):
        key = row["key"]
        module_id = key.split(":")[1] if key.count(":") >= 2 else ""
        rel = target_rel_path(row["course_name"], row["file_name"], module_id)
        if (
            rel is None
            or row["file_size"] > max_bytes
            or not same_origin(row["file_url"], config.base_url)
        ):
            store.set_download(key, SKIPPED)
            continue
        try:
            with atomic_writer(config.materi_dir, rel) as (fh, path):
                await client.download_file(row["file_url"], max_bytes, sink=fh.write)
        except LmsTokenError:
            raise
        except (LmsError, OSError, UnsafePathError) as exc:
            logger.warning("lms materi download failed: %s", type(exc).__name__)
            store.set_download(key, FAILED, attempt=True)
            failed += 1
            continue
        store.set_download(key, DONE, os.path.relpath(path, config.materi_dir))
        downloaded += 1
    return downloaded, failed


def search_materials(rows: Sequence, query: str) -> list:
    """All query words must appear in name, file name or course (accent/case-insensitive)."""
    words = normalize(query).split()
    if not words:
        return list(rows)
    out = []
    for r in rows:
        hay = normalize(f"{r['module_name']} {r['file_name']} {r['course_name']}")
        if all(w in hay for w in words):
            out.append(r)
    return out
