"""Class schedule sources behind one interface.

1. ``PayloadScheduleSource``: parse day/time/room text found in the course
   summary or custom fields returned by Moodle REST.
2. ``FileScheduleSource``: optional ``jadwal.yml`` / JSON file (path from env).
3. A Chromium based worker is intentionally not built (see README, future work).

Sources return ``ScheduleEntry`` lists and never raise on bad input.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
from typing import Iterable, Protocol

import yaml

from app.lms.models import DAY_NAMES, Course, ScheduleEntry
from app.lms.parse import normalize, strip_html

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 256 * 1024
_DAY_ALIASES = {
    "jumat": 4, "jum'at": 4, "sabtu": 5, "ahad": 6,
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}  # fmt: skip
_DAY_RE = re.compile(r"\b(" + "|".join([*DAY_NAMES, *_DAY_ALIASES]) + r")\b", re.IGNORECASE)
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3])[.:]([0-5]\d)\b")
_ROOM_RE = re.compile(
    r"(?i)\b((?:ruang(?:an)?|laboratorium|lab|gedung|kelas)\s+[\w.\-]+(?:\s+[\w.\-]+)?|online|daring|zoom)\b"
)
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3])[.:]([0-5]\d)$")


class ScheduleSource(Protocol):
    def entries(self, courses: Iterable[Course]) -> list[ScheduleEntry]: ...


def day_index(name: str) -> int | None:
    key = normalize(name).replace("'", "")
    if key in DAY_NAMES:
        return DAY_NAMES.index(key)
    if key == "jumat" or key == "jum at":
        return 4
    return _DAY_ALIASES.get(key)


def _hhmm(hour: str, minute: str) -> str:
    return f"{int(hour):02d}:{minute}"


def parse_schedule_text(text: str, course: Course) -> list[ScheduleEntry]:
    """Find lines with a day name and at least one HH.MM / HH:MM time."""
    found: dict[tuple[int, str], ScheduleEntry] = {}
    for line in strip_html(text).split("\n"):
        day_match = _DAY_RE.search(line)
        times = _TIME_RE.findall(line)
        if not day_match or not times:
            continue
        day = day_index(day_match.group(1))
        if day is None:
            continue
        start = _hhmm(*times[0])
        end = _hhmm(*times[1]) if len(times) > 1 else ""
        room_match = _ROOM_RE.search(line)
        room = room_match.group(1).strip() if room_match else ""
        found[(day, start)] = ScheduleEntry(
            course.id, course.fullname, day, start, end, room, _teacher(course)
        )
    return sorted(found.values(), key=_sort_key)


def _teacher(course: Course) -> str:
    return ", ".join(course.teachers)[:120]


def _first(item: dict, *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def parse_jadwal_json(value: str, course: Course) -> list[ScheduleEntry]:
    """Parse a ``jadwal_kelas`` custom field: a JSON list of sessions.

    Tolerant: empty values, invalid JSON, non-list JSON and bad items give no
    entries for that item. A course may have several sessions per week.
    """
    text = (value or "").strip()
    if not text or text[0] not in "[{":
        return []
    try:
        data = json.loads(html.unescape(text))
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    found: dict[tuple[int, str], ScheduleEntry] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        day = day_index(_first(item, "nama_hari", "hari", "day"))
        start = _HHMM_RE.match(_first(item, "jam_mulai", "mulai", "start"))
        end_raw = _first(item, "jam_selesai", "selesai", "end")
        end = _HHMM_RE.match(end_raw) if end_raw else None
        if day is None or not start:
            continue
        start_s = _hhmm(*start.groups())
        found[(day, start_s)] = ScheduleEntry(
            course.id,
            course.fullname,
            day,
            start_s,
            _hhmm(*end.groups()) if end else "",
            _first(item, "ruang_kuliah", "ruang", "room")[:60],
            _teacher(course),
        )
    return sorted(found.values(), key=_sort_key)


def _sort_key(e: ScheduleEntry) -> tuple[int, str, int]:
    return (e.day, e.start, e.course_id)


class PayloadScheduleSource:
    """Schedule text embedded in the REST course payload."""

    def entries(self, courses: Iterable[Course]) -> list[ScheduleEntry]:
        out: list[ScheduleEntry] = []
        for course in courses:
            structured: list[ScheduleEntry] = []
            for _name, value in course.customfields:
                structured.extend(parse_jadwal_json(value, course))
            if structured:
                out.extend(structured)
                continue
            texts = [course.summary, *(value for _name, value in course.customfields)]
            out.extend(parse_schedule_text("\n".join(t for t in texts if t), course))
        return sorted(out, key=_sort_key)


class FileScheduleSource:
    """Schedule from an optional YAML/JSON file. Invalid items are skipped.

    Accepted shape: a list (or ``{"jadwal": [...]}``) of items with
    ``matkul``, ``hari``, ``mulai``, optional ``selesai`` and ``ruang``.
    ``matkul`` matches a course whose name contains it (accent/case-insensitive).
    """

    def __init__(self, path: str) -> None:
        self._path = path

    def entries(self, courses: Iterable[Course]) -> list[ScheduleEntry]:
        if not self._path:
            return []
        items = self._load()
        course_list = list(courses)
        out: dict[tuple[int, int, str], ScheduleEntry] = {}
        for item in items:
            entry = self._to_entry(item, course_list)
            if entry is not None:
                out[(entry.course_id, entry.day, entry.start)] = entry
        return sorted(out.values(), key=_sort_key)

    def _load(self) -> list[object]:
        try:
            if os.path.getsize(self._path) > MAX_FILE_BYTES:
                logger.warning("jadwal file too large; ignored")
                return []
            with open(self._path, encoding="utf-8") as fh:
                raw = fh.read()
            data = json.loads(raw) if self._path.lower().endswith(".json") else yaml.safe_load(raw)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, yaml.YAMLError) as exc:
            logger.warning("jadwal file unreadable (%s)", type(exc).__name__)
            return []
        if isinstance(data, dict):
            data = data.get("jadwal")
        return list(data) if isinstance(data, list) else []

    @staticmethod
    def _to_entry(item: object, courses: list[Course]) -> ScheduleEntry | None:
        if not isinstance(item, dict):
            return None
        name = normalize(str(item.get("matkul") or ""))
        day = day_index(str(item.get("hari") or ""))
        start = _HHMM_RE.match(str(item.get("mulai") or "").strip())
        end_raw = str(item.get("selesai") or "").strip()
        end = _HHMM_RE.match(end_raw) if end_raw else None
        if not name or day is None or not start or (end_raw and not end):
            return None
        course = next(
            (c for c in courses if name in normalize(c.fullname) or name in normalize(c.shortname)),
            None,
        )
        if course is None:
            return None
        return ScheduleEntry(
            course.id,
            course.fullname,
            day,
            _hhmm(*start.groups()),
            _hhmm(*end.groups()) if end else "",
            str(item.get("ruang") or "").strip()[:60],
        )


class ChainScheduleSource:
    """First source that yields entries wins (payload, then file)."""

    def __init__(self, *sources: ScheduleSource) -> None:
        self._sources = sources

    def entries(self, courses: Iterable[Course]) -> list[ScheduleEntry]:
        course_list = list(courses)
        for source in self._sources:
            result = source.entries(course_list)
            if result:
                return result
        return []


class MergeScheduleSource:
    """Union of all sources. A later source replaces an earlier entry for the
    same course, day and start time, so a manual file can refine the LMS data."""

    def __init__(self, *sources: ScheduleSource) -> None:
        self._sources = sources

    def entries(self, courses: Iterable[Course]) -> list[ScheduleEntry]:
        course_list = list(courses)
        merged: dict[tuple[int, int, str], ScheduleEntry] = {}
        for source in self._sources:
            for e in source.entries(course_list):
                merged[(e.course_id, e.day, e.start)] = e
        return sorted(merged.values(), key=_sort_key)
