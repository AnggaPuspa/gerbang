"""Drive folder plan for the active LMS courses: ``courses/<semester>/<slug>``. Pure.

Semester per course, one rule for the whole set so a real semester never splits in two:
1. the text label or period code of the course;
2. else the majority semester of the courses that have a label or code (ties: the latest);
3. only when no course has a label or code: the course's own start date, and a course
   without a start date joins the majority of the dated ones;
4. else the semester of the clock date, or ``tanpa-semester`` when even that is impossible.
Never raises.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from app.config import COURSES_BANK
from app.lms.course_names import normalize_course
from app.lms.semester import FALLBACK_SLUG, current_semester, semester_from_date

BANK = COURSES_BANK
MAX_COURSES = 50


@dataclass(frozen=True)
class PlannedCourse:
    course_id: int
    clean_name: str
    slug: str
    code: str
    semester: str  # "2026-ganjil", or "tanpa-semester"
    detected: bool  # False when the semester came from the fallback

    @property
    def path(self) -> str:
        return f"{BANK}/{self.semester}/{self.slug}"


def plan_courses(courses: Iterable[Any], now: datetime | None = None) -> list[PlannedCourse]:
    """One entry per usable course, in input order. Courses without a usable name are skipped."""
    infos = []
    for course in list(courses)[:MAX_COURSES]:
        info = normalize_course(  # no start date here: it is the last resort, see below
            getattr(course, "fullname", ""),
            getattr(course, "shortname", ""),
            getattr(course, "idnumber", ""),
            getattr(course, "category", ""),
            0,
        )
        if info.slug:
            infos.append((getattr(course, "id", 0), info, semester_from_date(getattr(course, "startdate", 0))))
    labelled = current_semester((i.semester for _, i, _ in infos))
    dated = current_semester((d for _, _, d in infos), now) if labelled is None else None
    fallback = (labelled or dated)
    fallback_slug = fallback.slug if fallback else FALLBACK_SLUG
    plans = []
    for cid, info, date_sem in infos:
        sem = info.semester or labelled or date_sem
        plans.append(
            PlannedCourse(
                int(cid) if isinstance(cid, int) else 0,
                info.clean_name,
                info.slug,
                info.code,
                sem.slug if sem else fallback_slug,
                info.semester is not None,
            )
        )
    return plans


def folder_paths(plans: Iterable[PlannedCourse]) -> list[str]:
    """Distinct course folders, sorted. Courses with the same clean name share one folder."""
    return sorted({p.path for p in plans})


def semester_paths(plans: Iterable[PlannedCourse]) -> list[str]:
    return sorted({f"{BANK}/{p.semester}" for p in plans})
