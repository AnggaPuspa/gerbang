"""Course materials from two sources: files under courses/_materi and live Moodle contents.

Local files are found and read only through the safe ``Drive`` layer. Live items keep their
file URL internally for the guarded download; it is never put in a tool result.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.lms_live.client import LmsLiveError
from app.lms_live.doc_text import kind_of
from app.lms_live.tools_common import (
    LiveContext,
    LiveCourse,
    as_int,
    as_str,
    dicts,
    show,
)
from app.paths import Drive, DrivePathError

MATERI_DIR = "courses/_materi"
MAX_LOCAL_FILES = 2000
FILE_TYPES = ("file",)


@dataclass(frozen=True)
class LocalMaterial:
    rel: str
    name: str  # file name without extension, dashes as spaces
    course_name: str  # folder name, dashes as spaces


@dataclass(frozen=True)
class LiveMaterial:
    course_id: int
    course_name: str
    section: str
    module: str
    modname: str
    cmid: int
    file_name: str
    url: str  # internal use only
    size: int
    mime: str
    modified: int
    order: int

    @property
    def name(self) -> str:
        return f"{self.module} {self.file_name}".strip()

    @property
    def label(self) -> str:
        return f"{self.module} - {self.file_name} ({self.course_name})"


def _spaced(text: str) -> str:
    return " ".join(text.replace("-", " ").replace("_", " ").split())


def local_materials(drive: Drive) -> list[LocalMaterial]:
    """Readable files below ``courses/_materi``, sorted by path."""
    try:
        rel, real = drive.resolve(MATERI_DIR)
    except DrivePathError:
        return []
    if not real.is_dir():
        return []
    out: list[LocalMaterial] = []
    for entry in drive.walk_files(rel, real):
        if kind_of(entry.name) is None:
            continue
        parts = entry.rel.split("/")
        stem = entry.name.rsplit(".", 1)[0]
        folder = parts[-2] if len(parts) > 2 and parts[-2] != "_materi" else ""
        out.append(LocalMaterial(entry.rel, _spaced(stem), _spaced(folder)))
        if len(out) >= MAX_LOCAL_FILES:
            break
    out.sort(key=lambda m: m.rel)
    return out


def parse_contents(course: LiveCourse, sections: Any, types: tuple[str, ...] = FILE_TYPES) -> list[LiveMaterial]:
    """Flatten ``core_course_get_contents`` into items (visible modules only)."""
    out: list[LiveMaterial] = []
    for s_index, section in enumerate(dicts(sections)):
        section_name = show(section.get("name"), 80)
        for module in dicts(section.get("modules")):
            if module.get("visible") == 0:
                continue
            for content in dicts(module.get("contents")):
                if as_str(content.get("type")) not in types or not content.get("filename"):
                    continue
                out.append(
                    LiveMaterial(
                        course.id, course.name, section_name, show(module.get("name"), 100),
                        as_str(module.get("modname")), as_int(module.get("id")),
                        show(content.get("filename"), 150), as_str(content.get("fileurl")),
                        as_int(content.get("filesize")), as_str(content.get("mimetype")).lower()[:100],
                        as_int(content.get("timemodified")), s_index,
                    )
                )
    out.sort(key=lambda m: (m.course_name.casefold(), m.order, m.module.casefold(), m.file_name.casefold()))
    return out


async def live_materials(
    ctx: LiveContext, courses: list[LiveCourse], types: tuple[str, ...] = FILE_TYPES
) -> list[LiveMaterial]:
    """Contents of each course, one request at a time. Unreadable courses are skipped."""
    out: list[LiveMaterial] = []
    for course in courses:
        try:
            sections = await ctx.client.call("core_course_get_contents", {"courseid": course.id})
        except LmsLiveError as exc:
            if exc.user_message.startswith("Token LMS"):
                raise
            continue  # one unreadable course must not hide the others
        out.extend(parse_contents(course, sections, types))
    return out
