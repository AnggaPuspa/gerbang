"""Deterministic Hindsight sync docs written to ``courses/_lms/``.

Files: ``jadwal.md``, ``matkul-aktif.md``, ``tugas-status.md`` (ingested by
gerbang-drive into Hindsight) and ``snapshot.json`` (read by the MCP tools,
never ingested). Content is a pure function of the lms.db rows: sorted, absolute
dates, no timestamps, no relative phrases. A file whose content is unchanged is
not rewritten, so Hindsight is not re-ingested (and LLM quota is not spent).
``snapshot.json`` has the same rule, but its mtime is refreshed on every
successful sync so readers can detect a stale snapshot.

The schema of ``snapshot.json`` is documented in
``.kiro/specs/lms-integration/design.md``. Bump ``SNAPSHOT_SCHEMA_VERSION`` on
any incompatible change.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Sequence

from app.capture.writer import atomic_write
from app.lms.format import format_deadline, to_local
from app.lms.models import DAY_NAMES, Assignment, Course, ScheduleEntry
from app.lms.store import LmsStore
from app.security import UnsafePathError, open_nofollow, safe_path
from app.tz import ZONE_NAME, tz_label

logger = logging.getLogger(__name__)

SNAPSHOT_SCHEMA_VERSION = 1
FILE_JADWAL = "jadwal.md"
FILE_MATKUL = "matkul-aktif.md"
FILE_TUGAS = "tugas-status.md"
FILE_SNAPSHOT = "snapshot.json"
MAX_READ_BYTES = 4 * 1024 * 1024


def _entry_time(e: ScheduleEntry) -> str:
    return f"{e.start}-{e.end}" if e.end else e.start


def _course_sort(courses: Sequence[Course]) -> list[Course]:
    return sorted(courses, key=lambda c: (c.fullname.casefold(), c.fullname, c.id))


def _schedule_sort(entries: Sequence[ScheduleEntry]) -> list[ScheduleEntry]:
    return sorted(entries, key=lambda e: (e.day, e.start, e.course_name.casefold(), e.course_id))


def _assignment_sort(items: Sequence[Assignment]) -> list[Assignment]:
    return sorted(items, key=lambda a: (a.deadline_ts, a.course_name.casefold(), a.name.casefold(), a.id))


def render_jadwal(entries: Sequence[ScheduleEntry]) -> str:
    lines = ["# Jadwal kuliah mingguan", ""]
    ordered = _schedule_sort(entries)
    if not ordered:
        lines.append("Belum ada jadwal kuliah yang tercatat.")
    for day in range(7):
        items = [e for e in ordered if e.day == day]
        if not items:
            continue
        lines += [f"## {DAY_NAMES[day].capitalize()}", ""]
        for e in items:
            room = f", {e.room}" if e.room else ""
            teacher = f" (dosen: {e.teacher})" if e.teacher else ""
            lines.append(f"- {_entry_time(e)} {tz_label()}: {e.course_name}{room}{teacher}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def render_matkul(courses: Sequence[Course], entries: Sequence[ScheduleEntry]) -> str:
    lines = ["# Mata kuliah aktif", ""]
    ordered = _course_sort(courses)
    if not ordered:
        lines.append("Belum ada mata kuliah aktif yang tercatat.")
    for c in ordered:
        lines.append(f"## {c.fullname}")
        if c.shortname and c.shortname != c.fullname:
            lines.append(f"- Kode: {c.shortname}")
        slots = [e for e in _schedule_sort(entries) if e.course_id == c.id]
        for e in slots:
            room = f", {e.room}" if e.room else ""
            lines.append(f"- Jadwal: {DAY_NAMES[e.day].capitalize()} {_entry_time(e)} {tz_label()}{room}")
        if not slots:
            lines.append("- Jadwal: belum tercatat")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def render_tugas(items: Sequence[Assignment]) -> str:
    lines = ["# Tugas yang belum dikumpulkan", ""]
    ordered = _assignment_sort(items)
    if not ordered:
        lines.append("Tidak ada tugas yang belum dikumpulkan.")
    for a in ordered:
        course = a.course_name or "-"
        lines.append(f"- {a.name} ({course}), batas {format_deadline(a.deadline_ts)}")
    return "\n".join(lines).rstrip("\n") + "\n"


def build_snapshot(store: LmsStore) -> dict[str, Any]:
    """Plain dict for ``snapshot.json`` (no secrets, no file URLs, no timestamps)."""
    courses = _course_sort(store.list_courses())
    schedule = _schedule_sort(store.list_schedule())
    assignments = _assignment_sort(store.list_assignments())
    materials = sorted(
        store.list_materials(),
        key=lambda r: (r["course_name"].casefold(), r["section"], r["module_name"], r["key"]),
    )
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "timezone": ZONE_NAME,
        "courses": [{"id": c.id, "shortname": c.shortname, "name": c.fullname} for c in courses],
        "schedule": [
            {
                "course_id": e.course_id,
                "course": e.course_name,
                "day": e.day,
                "day_name": DAY_NAMES[e.day],
                "start": e.start,
                "end": e.end,
                "room": e.room,
                "teacher": e.teacher,
            }
            for e in schedule
        ],
        "assignments": [
            {
                "id": a.id,
                "course_id": a.course_id,
                "course": a.course_name,
                "name": a.name,
                "deadline_ts": a.deadline_ts,
                "deadline": to_local(a.deadline_ts).isoformat(timespec="minutes"),
                "url": a.url,
            }
            for a in assignments
        ],
        "materials": [
            {
                "key": r["key"],
                "course_id": r["course_id"],
                "course": r["course_name"],
                "section": r["section"],
                "name": r["module_name"],
                "type": r["modname"],
                "file_name": r["file_name"],
                "mimetype": r["mimetype"],
                "size": r["file_size"],
                "time_modified": r["time_modified"],
            }
            for r in materials
        ],
    }


def render_snapshot(store: LmsStore) -> str:
    return json.dumps(build_snapshot(store), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_all(store: LmsStore) -> dict[str, str]:
    courses = store.list_courses()
    schedule = store.list_schedule()
    return {
        FILE_JADWAL: render_jadwal(schedule),
        FILE_MATKUL: render_matkul(courses, schedule),
        FILE_TUGAS: render_tugas(store.list_assignments()),
        FILE_SNAPSHOT: render_snapshot(store),
    }


def _read_existing(root: str, name: str) -> str | None:
    try:
        path = safe_path(root, name)
        fd = open_nofollow(path, os.O_RDONLY)
    except (FileNotFoundError, UnsafePathError, OSError):
        return None
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_READ_BYTES + 1)
    if len(data) > MAX_READ_BYTES:
        return None
    return data.decode("utf-8", errors="replace")


def write_if_changed(root: str, name: str, content: str) -> bool:
    """Atomically write ``content`` unless the file already has it. True if written."""
    if _read_existing(root, name) == content:
        return False
    atomic_write(root, name, content)
    return True


def sync_docs(store: LmsStore, root: str) -> list[str]:
    """Write all docs; return the names that changed. Raises OSError/UnsafePathError."""
    if not os.path.isdir(root):
        raise FileNotFoundError("docs dir missing")
    changed: list[str] = []
    for name, content in render_all(store).items():
        if write_if_changed(root, name, content):
            changed.append(name)
        elif name == FILE_SNAPSHOT:
            try:  # freshness marker for readers; content is untouched
                os.utime(safe_path(root, name), None, follow_symlinks=False)
            except (OSError, UnsafePathError, NotImplementedError):
                pass
    return changed


class LmsDocsWriter:
    """``LmsSync`` listener: regenerate the docs after each successful sync."""

    def __init__(self, store: LmsStore, root: str) -> None:
        self._store = store
        self._root = root
        self._warned = False

    async def __call__(self) -> None:
        try:
            changed = await asyncio.to_thread(sync_docs, self._store, self._root)
        except (OSError, UnsafePathError) as exc:
            if not self._warned:  # one line per process, no paths or content
                logger.warning("lms docs not written: %s", type(exc).__name__)
                self._warned = True
            return
        self._warned = False
        if changed:
            logger.info("lms docs updated: %d file(s)", len(changed))
