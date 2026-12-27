"""Pure folder routing for uploads: pick the course folder from the strongest evidence.

Order of evidence: folder asked by the user, course written in the file content or
cover, course of the running conversation, then the file name. The target of an active
course is always ``courses/<semester>/<slug>``; folders that already exist in Drive
(legacy ``courses/<slug>``) are never chosen here, only recognised when named.
Several plausible courses give no choice but a candidate list, so the caller asks once.
No I/O, no logging.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from app.config import COURSES_BANK
from app.lms.course_names import course_slug, normalize_course
from app.lms.course_plan import plan_courses
from app.lms.parse import normalize
from app.uploads.course_match import MAX_COURSES, decide, match_course

__all__ = [
    "BANK", "CourseRef", "FolderChoice", "Route", "course_of_folder", "course_ref",
    "match_course", "pick_folder", "refs_for_courses", "route",
]

BANK = COURSES_BANK
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
SEMESTER_DIR = re.compile(r"^(?:\d{4}-(?:ganjil|genap)|tanpa-semester)$")


@dataclass(frozen=True)
class CourseRef:
    name: str  # clean course name, lowercase and accent-free, for matching
    code: str = ""  # normalized, e.g. "cs23a0101"
    semester: str = ""  # "2026-ganjil"; "" when not resolved yet
    display: str = ""  # clean name as shown to the user

    @property
    def slug(self) -> str:
        return course_slug(self.name)

    @property
    def folder(self) -> str:
        """Drive folder of this course; the semester level is present once resolved."""
        return f"{BANK}/{self.semester}/{self.slug}" if self.semester else f"{BANK}/{self.slug}"

    @property
    def shown(self) -> str:
        return self.display or " ".join(w.capitalize() for w in self.name.split())


@dataclass(frozen=True)
class FolderChoice:
    folder: str
    reason: str
    confidence: str  # "high" | "medium"
    course: str = ""  # course name this folder stands for, "" for a plain request
    source: str = ""  # "explicit" | "content" | "topic" | "name"


@dataclass(frozen=True)
class Route:
    choice: FolderChoice | None
    candidates: tuple[CourseRef, ...] = ()  # plausible courses when the evidence is ambiguous


def course_ref(
    fullname: str,
    shortname: str = "",
    idnumber: str = "",
    category: str = "",
    startdate: int = 0,
) -> CourseRef | None:
    """CourseRef from LMS names, or None when no usable name is left (semester not resolved)."""
    info = normalize_course(fullname, shortname, idnumber, category, startdate)
    if not info.slug:
        return None
    return CourseRef(normalize(info.clean_name), info.code, "", info.clean_name)


def refs_for_courses(courses: Iterable[Any], now: datetime | None = None) -> list[CourseRef]:
    """Course refs with their semester resolved against the other active courses."""
    refs = []
    for plan in plan_courses(courses, now):
        refs.append(CourseRef(normalize(plan.clean_name), plan.code, plan.semester, plan.clean_name))
    return refs


def _squash(text: str) -> str:
    return _NON_ALNUM.sub("", normalize(text))


def course_of_folder(folder: str, courses: list[CourseRef], existing: list[str] | None = None) -> CourseRef | None:
    """Course a ``courses/[<semester>/]<x>`` folder stands for, or None for other folders.

    Legacy folders (``courses/datamining``) are recognised by name so an explicit
    request for them is understood; the router never picks them by itself.
    """
    parts = [p for p in folder.split("/") if p]
    if len(parts) < 2 or parts[0].casefold() != BANK:
        return None
    leaf = parts[2] if len(parts) >= 3 and SEMESTER_DIR.match(parts[1].casefold()) else parts[1]
    key = _squash(leaf)
    for course in courses[:MAX_COURSES]:
        if _squash(course.slug) == key:
            return course
    found = match_course(leaf.replace("-", " "), courses)
    return found[0] if found else None


def _choice(course: CourseRef, label: str, conf: str, source: str) -> FolderChoice:
    return FolderChoice(course.folder, f"{label} {course.shown}", conf, course.name, source)


def route(
    *,
    explicit: str,
    content_texts: list[str],
    topic_texts: list[str],
    name_texts: list[str],
    courses: list[CourseRef],
) -> Route:
    """Strongest-evidence folder, plus the candidates when the evidence names several courses."""
    if explicit:
        return Route(FolderChoice(explicit, "permintaan pengguna", "high", "", "explicit"))
    tiers = (
        ("content", content_texts, "isi atau sampul file menyebut", ("high", "medium")),
        ("topic", topic_texts, "topik percakapan menyebut", ("high",)),
        ("name", name_texts, "nama file menyebut", ("high",)),
    )
    pending: tuple[CourseRef, ...] = ()
    for source, texts, label, accepted in tiers:
        for text in texts:
            result = decide(text, courses) if text else None
            if result is None:
                continue
            if result.best is None:
                pending = pending or tuple(result.ambiguous)
                continue
            course, conf = result.best.course, "high" if result.best.exact else "medium"
            if conf not in accepted:
                continue
            if pending and course not in pending:
                return Route(None, pending)  # weaker evidence contradicts the ambiguous cover
            return Route(_choice(course, label, conf, source))
    return Route(None, pending)


def pick_folder(
    *,
    explicit: str,
    content_texts: list[str],
    topic_texts: list[str],
    name_texts: list[str],
    courses: list[CourseRef],
) -> FolderChoice | None:
    """Strongest-evidence folder, or None when nothing names exactly one course."""
    return route(
        explicit=explicit, content_texts=content_texts, topic_texts=topic_texts,
        name_texts=name_texts, courses=courses,
    ).choice
