"""Pure parsers from Moodle JSON payloads to LMS models. Tolerant of missing keys."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import replace
from typing import Any, Iterable

from app.lms.models import Assignment, Course, Material, SiteInfo

EXCLUDED_EVENT_TYPES = frozenset({"open", "gradingdue"})
_TAG_RE = re.compile(r"<[^>]+>")
_BREAK_RE = re.compile(r"(?i)<\s*(?:br|/p|/li|/div|/tr|/h\d)\s*/?>")
_DUE_SUFFIX_RE = re.compile(r"(?i)\s+(?:is due|jatuh tempo|due)\s*$")
_WS_RE = re.compile(r"[ \t\r\f\v]+")


def strip_html(text: str) -> str:
    """Convert HTML to plain text, keeping line breaks for block elements."""
    text = _BREAK_RE.sub("\n", text or "")
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = (_WS_RE.sub(" ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def normalize(text: str) -> str:
    """Lowercase, accent-free, single-spaced text for matching."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.lower().split())


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_site_info(data: dict[str, Any]) -> SiteInfo:
    functions = tuple(
        sorted(
            str(f["name"])
            for f in data.get("functions") or []
            if isinstance(f, dict) and f.get("name")
        )
    )
    expiry = _int(data.get("usertokenexpiry") or data.get("tokenexpiry")) or None
    return SiteInfo(
        user_id=_int(data.get("userid")),
        fullname=str(data.get("fullname") or ""),
        functions=functions,
        token_expiry_ts=expiry,
    )


def parse_courses(items: Iterable[dict[str, Any]], now_ts: int) -> list[Course]:
    """Keep visible courses that have not ended. Sorted by id."""
    courses: list[Course] = []
    for item in items:
        course_id = _int(item.get("id"))
        if course_id <= 0 or item.get("hidden"):
            continue
        end = _int(item.get("enddate"))
        if end and end < now_ts:
            continue
        fields = tuple(
            (str(f.get("name") or f.get("shortname") or ""), strip_html(str(f.get("value") or "")))
            for f in item.get("customfields") or []
            if isinstance(f, dict)
        )
        courses.append(
            Course(
                id=course_id,
                shortname=str(item.get("shortname") or ""),
                fullname=str(item.get("fullname") or item.get("shortname") or f"Course {course_id}"),
                summary=strip_html(str(item.get("summary") or "")),
                customfields=fields,
                idnumber=str(item.get("idnumber") or "")[:80],
                category=str(item.get("categoryname") or "")[:120],
                startdate=max(0, _int(item.get("startdate"))),
            )
        )
    return sorted(courses, key=lambda c: c.id)


def parse_course_details(
    items: Iterable[dict[str, Any]],
) -> dict[int, tuple[tuple[tuple[str, str], ...], tuple[str, ...]]]:
    """Map course id -> (custom fields with raw values, lecturer names)."""
    out: dict[int, tuple[tuple[tuple[str, str], ...], tuple[str, ...]]] = {}
    for item in items:
        course_id = _int(item.get("id"))
        if course_id <= 0:
            continue
        fields = tuple(
            (str(f.get("shortname") or f.get("name") or ""), str(f.get("value") or ""))
            for f in item.get("customfields") or []
            if isinstance(f, dict)
        )
        names: list[str] = []
        for contact in item.get("contacts") or []:
            if isinstance(contact, dict):
                name = strip_html(str(contact.get("fullname") or "")).strip()
                if name and name not in names:
                    names.append(name)
        out[course_id] = (fields, tuple(names))
    return out


def enrich_courses(courses: Iterable[Course], details: dict[int, Any]) -> list[Course]:
    """Add custom fields and lecturers from ``core_course_get_courses_by_field``."""
    out: list[Course] = []
    for c in courses:
        extra = details.get(c.id)
        if not extra:
            out.append(c)
            continue
        fields, teachers = extra
        known = {name for name, _ in c.customfields}
        merged = c.customfields + tuple(f for f in fields if f[0] not in known)
        out.append(replace(c, customfields=merged, teachers=teachers or c.teachers))
    return out


def clean_event_name(name: str) -> str:
    return _DUE_SUFFIX_RE.sub("", strip_html(name)).strip()


def parse_action_events(events: Iterable[dict[str, Any]]) -> list[Assignment]:
    """Turn calendar action events into pending assignments (open/gradingdue dropped)."""
    out: dict[str, Assignment] = {}
    for ev in events:
        if str(ev.get("eventtype") or "").lower() in EXCLUDED_EVENT_TYPES:
            continue
        deadline = _int(ev.get("timesort"))
        if deadline <= 0:
            continue
        course = ev.get("course") if isinstance(ev.get("course"), dict) else {}
        module, instance = ev.get("modulename"), _int(ev.get("instance"))
        key = f"{module}:{instance}" if module and instance else f"event:{_int(ev.get('id'))}"
        if key == "event:0":
            continue
        out[key] = Assignment(
            id=key,
            course_id=_int(course.get("id")),
            course_name=str(course.get("fullname") or course.get("shortname") or ""),
            name=clean_event_name(str(ev.get("name") or ev.get("activityname") or key)),
            deadline_ts=deadline,
            url=str(ev.get("url") or ""),
        )
    return sorted(out.values(), key=lambda a: (a.deadline_ts, a.id))


TRACKED_MODULES = frozenset({"resource", "folder", "url", "page", "book"})


def parse_contents(course: Course, sections: Iterable[dict[str, Any]]) -> list[Material]:
    """Flatten ``core_course_get_contents`` into material items.

    Files become one item each. Other tracked modules (links, pages) become one
    item without a file. Assignments, quizzes and forums are not materials.
    """
    out: dict[str, Material] = {}
    for section in sections:
        if not isinstance(section, dict):
            continue
        section_name = strip_html(str(section.get("name") or "")).replace("\n", " ")
        for module in section.get("modules") or []:
            if not isinstance(module, dict) or module.get("visible") == 0:
                continue
            modname = str(module.get("modname") or "")
            module_id = _int(module.get("id"))
            if modname not in TRACKED_MODULES or module_id <= 0:
                continue
            name = strip_html(str(module.get("name") or "")).replace("\n", " ") or modname
            files = [
                c
                for c in module.get("contents") or []
                if isinstance(c, dict) and c.get("type") == "file" and c.get("filename")
            ]
            if not files:
                key = f"{course.id}:{module_id}:"
                out[key] = Material(key, course.id, course.fullname, section_name, name, modname)
                continue
            for c in files:
                filename = str(c.get("filename"))
                path = str(c.get("filepath") or "/")
                key = f"{course.id}:{module_id}:{path}{filename}"
                out[key] = Material(
                    key=key,
                    course_id=course.id,
                    course_name=course.fullname,
                    section=section_name,
                    module_name=name,
                    modname=modname,
                    file_name=filename,
                    file_url=str(c.get("fileurl") or ""),
                    file_size=_int(c.get("filesize")),
                    mimetype=str(c.get("mimetype") or ""),
                    time_modified=_int(c.get("timemodified")),
                )
    return sorted(out.values(), key=lambda m: m.key)
