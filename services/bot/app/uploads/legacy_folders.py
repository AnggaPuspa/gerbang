"""Read-only view of the course folders already in Drive (``courses`` on the ro mount).

Legacy folders are the flat ``courses/<name>`` ones from before semester folders
(for example ``datamining`` or ``entrepreneur-pagi1``). They are only listed, never
moved, renamed or deleted; migrating them is a manual step the user decides.
"""
from __future__ import annotations

import os
from typing import Any

from app.drive.reader import DriveError
from app.uploads.folder_choice import BANK, SEMESTER_DIR, CourseRef, course_of_folder

MAX_DIRS = 200
MAX_SEMESTERS = 30


def _scan(reader: Any, rel: str) -> list[str]:
    try:
        _rel, absolute = reader.resolve(rel)
        entries = [e.name for e in os.scandir(absolute) if e.is_dir(follow_symlinks=False)]
    except (DriveError, OSError, AttributeError):
        return []
    return sorted(entries)[:MAX_DIRS]


def legacy_folders(reader: Any) -> list[str]:
    """Names of flat course folders directly under courses (no ``_`` or semester folders)."""
    if reader is None:
        return []
    return [
        n for n in _scan(reader, BANK)
        if not n.startswith(("_", ".")) and not SEMESTER_DIR.match(n.casefold())
    ]


def semester_course_dirs(reader: Any) -> list[str]:
    """Relative paths ``courses/<semester>/<course>`` that exist."""
    if reader is None:
        return []
    out: list[str] = []
    for sem in [n for n in _scan(reader, BANK) if SEMESTER_DIR.match(n.casefold())][:MAX_SEMESTERS]:
        out += [f"{BANK}/{sem}/{n}" for n in _scan(reader, f"{BANK}/{sem}") if not n.startswith(("_", "."))]
    return out


def legacy_report(reader: Any, courses: list[CourseRef]) -> list[tuple[str, str]]:
    """(legacy folder, folder it could move to or '') pairs. Informational only."""
    pairs = []
    for name in legacy_folders(reader):
        ref = course_of_folder(f"{BANK}/{name}", courses)
        pairs.append((f"{BANK}/{name}", ref.folder if ref and ref.semester else ""))
    return pairs
