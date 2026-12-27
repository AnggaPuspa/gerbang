"""Moodle assignments for ``lms_tugas_detail``: parsing, lookup and submission status.

Adapted from gerbang-bot app/lms/assign_detail.py. Attachment URLs are kept only when
they are https on the LMS host; the model never sees them. Only the submission STATUS is read.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any

from app.lms_live.client import LiveClient, LmsLiveError, same_origin
from app.lms_live.html_text import html_to_text
from app.lms_live.tools_common import (
    LiveContext,
    LiveCourse,
    as_int,
    as_str,
    course_ids,
    course_names,
    dicts,
    show,
)
from app.lms_live.urls import page_url

STATUS_UNKNOWN = "status tidak diketahui"
PLAIN_FORMAT = 2
_GRADING = {"graded": "Sudah dinilai.", "notgraded": "Belum dinilai."}


@dataclass(frozen=True)
class Attachment:
    name: str
    size: int
    mime: str
    url: str  # "" when it must never be downloaded


@dataclass(frozen=True)
class Assignment:
    id: int
    cmid: int
    course_id: int
    course_name: str
    name: str
    due: int
    raw: dict[str, Any]


def find_assignment_item(items: Any, ref: Any) -> dict[str, Any] | None:
    """Item whose ``cmid`` equals ``ref``, else whose ``id`` does (cmid owner wins)."""
    wanted = as_int(ref)
    rows = dicts(items)
    if not wanted:
        return None
    for key in ("cmid", "id"):
        for row in rows:
            if as_int(row.get(key)) == wanted:
                return row
    return None


async def list_assignments(ctx: LiveContext, courses: list[LiveCourse]) -> list[Assignment]:
    data = await ctx.client.call("mod_assign_get_assignments", {"courseids": course_ids(courses)})
    names = course_names(courses)
    out: list[Assignment] = []
    for block in dicts(data.get("courses") if isinstance(data, dict) else None):
        cid = as_int(block.get("id"))
        for item in dicts(block.get("assignments")):
            name = show(item.get("name"))
            if name:
                out.append(
                    Assignment(
                        as_int(item.get("id")), as_int(item.get("cmid")), cid,
                        names.get(cid) or show(block.get("fullname")), name,
                        as_int(item.get("duedate")), item,
                    )
                )
    out.sort(key=lambda a: (a.due or 2**40, a.name.casefold(), a.id))
    return out


def _text(raw: Any, fmt: Any, max_chars: int) -> str:
    body = as_str(raw)
    if as_int(fmt) == PLAIN_FORMAT:
        body = html.escape(body)
    return html_to_text(body, max_chars)[0]


def instruction_text(item: dict[str, Any], max_chars: int) -> str:
    parts = (
        _text(item.get("intro"), item.get("introformat"), max_chars),
        _text(item.get("activity"), item.get("activityformat"), max_chars),
    )
    return "\n".join(p for p in parts if p)


def attachments_of(item: dict[str, Any], base_url: str) -> list[Attachment]:
    out: list[Attachment] = []
    for raw in dicts(item.get("introattachments")):
        name = show(raw.get("filename"), 200)
        url = as_str(raw.get("fileurl"))
        if name:
            out.append(
                Attachment(
                    name, as_int(raw.get("filesize")), as_str(raw.get("mimetype")).lower()[:100],
                    url if same_origin(url, base_url) else "",
                )
            )
    return out


def status_text(payload: Any) -> str:
    """One plain sentence about the submission (status only, no file names or content)."""
    last = payload.get("lastattempt") if isinstance(payload, dict) else None
    if not isinstance(last, dict):
        return STATUS_UNKNOWN
    sub = last.get("submission")
    state = as_str(sub.get("status")) if isinstance(sub, dict) else ""
    text = {
        "submitted": "Sudah dikumpulkan.",
        "draft": "Ada draft tersimpan, belum dikumpulkan.",
        "reopened": "Pengumpulan dibuka kembali.",
    }.get(state, "Belum dikumpulkan.")
    extra = _GRADING.get(as_str(last.get("gradingstatus")))
    return f"{text} {extra}" if extra else text


async def submission_status(client: LiveClient, assign_id: int) -> str:
    """Status sentence; a failure other than an invalid token gives STATUS_UNKNOWN."""
    try:
        return status_text(await client.call("mod_assign_get_submission_status", {"assignid": assign_id}))
    except LmsLiveError as exc:
        if exc.user_message.startswith("Token LMS"):
            raise
        return STATUS_UNKNOWN


def assignment_page(base_url: str, item: Assignment) -> str:
    return page_url(base_url, "assign", item.cmid) if item.cmid else ""
