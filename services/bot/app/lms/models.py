"""Plain data records shared by the LMS modules."""

from __future__ import annotations

from dataclasses import dataclass

DAY_NAMES = ("senin", "selasa", "rabu", "kamis", "jumat", "sabtu", "minggu")


@dataclass(frozen=True)
class Course:
    id: int
    shortname: str
    fullname: str
    summary: str = ""
    # Raw custom field "name: value" pairs, used by the schedule source.
    customfields: tuple[tuple[str, str], ...] = ()
    teachers: tuple[str, ...] = ()
    # Semester hints for Drive folders (see app/lms/semester.py); all optional.
    idnumber: str = ""
    category: str = ""
    startdate: int = 0


@dataclass(frozen=True)
class Assignment:
    id: str  # stable key, e.g. "assign:12" (module + instance) or "event:99"
    course_id: int
    course_name: str
    name: str
    deadline_ts: int  # epoch seconds (UTC)
    url: str = ""


@dataclass(frozen=True)
class ScheduleEntry:
    course_id: int
    course_name: str
    day: int  # 0 = Monday ... 6 = Sunday
    start: str  # "HH:MM"
    end: str  # "HH:MM" or ""
    room: str = ""
    teacher: str = ""


@dataclass(frozen=True)
class SiteInfo:
    user_id: int
    fullname: str
    functions: tuple[str, ...] = ()
    token_expiry_ts: int | None = None


@dataclass(frozen=True)
class Material:
    """One tracked course item (a file or a link) from ``core_course_get_contents``."""

    key: str  # stable: "<course_id>:<module_id>:<file path+name>"
    course_id: int
    course_name: str
    section: str
    module_name: str
    modname: str  # resource, folder, url, page, ...
    file_name: str = ""  # "" for items without a file
    file_url: str = ""  # never includes a token
    file_size: int = 0
    mimetype: str = ""
    time_modified: int = 0
