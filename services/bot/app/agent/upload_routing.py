"""Evidence for ``drive_upload`` routing: active LMS courses, chat topic, legacy folders.

Everything here is a hint. A failure in any source only removes that hint; nothing raises
and no name, path or text is logged.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

from app.agent.copy import DOC_ROW_TAG
from app.agent.tools import ToolContext
from app.lms.parse import normalize
from app.uploads.folder_choice import BANK, SEMESTER_DIR, CourseRef, course_of_folder, refs_for_courses
from app.uploads.legacy_folders import legacy_folders

log = logging.getLogger(__name__)

MAX_ASK_COURSES = 8
ASK_PREFIX = "Mata kuliahnya"
ASK_COURSE = (
    "Mata kuliahnya belum jelas. Tanyakan satu pertanyaan singkat ke pengguna: file ini untuk "
    "mata kuliah yang mana? Pilihan: {options}. Setelah dijawab, panggil drive_upload lagi "
    "dengan folder dari pilihan itu. Belum ada yang diunggah."
)
ASK_AMBIGUOUS = (
    "Mata kuliahnya ambigu, bisa {options}. Tanyakan satu pertanyaan singkat ke pengguna mau "
    "yang mana, lalu panggil drive_upload lagi dengan folder dari pilihan itu "
    "(courses/<semester>/<matkul>). Belum ada yang diunggah."
)


@dataclass
class Routing:
    """Evidence shared by all files of one drive_upload call."""

    courses: list[CourseRef]
    legacy: list[str]
    topics: list[str]


async def lms_courses(ctx: ToolContext) -> list[CourseRef]:
    """Courses of the current LMS snapshot with their semester; [] when LMS is off."""
    sync = ctx.bot_data.get("lms_sync") if isinstance(ctx.bot_data, dict) else None
    store = getattr(sync, "store", None)
    if store is None:
        return []
    try:
        rows = await asyncio.to_thread(store.list_courses)
    except Exception as exc:  # noqa: BLE001 - routing falls back to other evidence
        log.info("lms course list skipped: %s", type(exc).__name__)
        return []
    return refs_for_courses(rows, getattr(ctx, "now", None))


def topic_texts(ctx: ToolContext, settings: Any) -> list[str]:
    """Recent chat rows, newest first, as topic evidence."""
    store = ctx.bot_data.get("store") if isinstance(ctx.bot_data, dict) else None
    if store is None:
        return []
    try:
        from app.agent import context as chat_context

        rows = chat_context.recent(
            store,
            ctx.now,
            int(getattr(settings, "agent_context_turns", 8)),
            int(getattr(settings, "agent_context_idle_hours", 12)),
            with_summary=False,
        )
    except Exception as exc:  # noqa: BLE001 - topic is a hint only
        log.info("topic rows skipped: %s", type(exc).__name__)
        return []
    # Real user turns only: file-received rows and bot replies carry file names, not topics.
    turns = [
        str(r.get("content", ""))[:600]
        for r in rows
        if r.get("role") == "user" and not str(r.get("content", "")).startswith(DOC_ROW_TAG)
    ]
    return list(reversed(turns[-6:]))


async def routing_for(ctx: ToolContext, settings: Any, reader: Any) -> Routing:
    legacy = await asyncio.to_thread(legacy_folders, reader) if reader is not None else []
    return Routing(await lms_courses(ctx), legacy, topic_texts(ctx, settings))


def ask_course(courses: list[CourseRef], candidates: tuple[CourseRef, ...] = ()) -> str:
    """Deterministic question text listing the candidates (or the active courses)."""
    if candidates:
        return ASK_AMBIGUOUS.format(options=" atau ".join(f"{c.shown} ({c.folder})" for c in candidates))
    shown = courses[:MAX_ASK_COURSES]
    options = "; ".join(f"{c.shown} ({c.folder})" for c in shown)
    return ASK_COURSE.format(options=options)


def _is_flat(folder: str) -> bool:
    parts = folder.split("/")
    return len(parts) == 2 and parts[0].casefold() == BANK and not SEMESTER_DIR.match(parts[1].casefold())


def redirect_flat(folder: str, routing: Routing, user_named: bool) -> tuple[str, str]:
    """(folder, note). A flat ``courses/<x>`` naming an active course goes to its semester folder.

    Kept as given: an existing legacy folder the user named themselves (explicit wins), and
    folders that match no active course. Nothing is moved; this only picks where a new file goes.
    """
    if not _is_flat(folder):
        return folder, ""
    leaf = folder.split("/")[1]
    if user_named and any(normalize(n) == normalize(leaf) for n in routing.legacy):
        return folder, ""
    course = course_of_folder(folder, routing.courses)
    if course is None or not course.semester:
        return folder, ""
    return course.folder, f"Folder: {course.folder} (struktur semester untuk {course.shown}; bukan {folder})\n"
