"""Moodle assignment detail: instructions, attachments and submission status.

Parsing is tolerant of missing keys and wrong types. All text that can reach the
model is plain text (see ``html_text``). Attachment URLs are kept only when they
are https on the LMS host; others are listed with an empty URL so they are never
downloaded. Nothing here logs content.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any

from app.lms.client import LmsError, LmsTokenError, same_origin
from app.lms.html_text import html_to_text
from app.lms.submit import describe_state, parse_state
from app.uploads.fence import neutralize

STATUS_UNKNOWN = "status tidak diketahui"
_PLAIN_FORMAT = 2
_NAME_LIMIT = 200
_GRADING = {"graded": "Sudah dinilai.", "notgraded": "Belum dinilai."}


@dataclass(frozen=True)
class Attachment:
    name: str
    size: int
    mime: str
    url: str  # "" when it must never be downloaded
    modified_ts: int


@dataclass(frozen=True)
class AssignDetail:
    assign_id: int
    cmid: int
    course_id: int
    name: str
    duedate_ts: int
    intro_text: str
    intro_truncated: bool
    activity_text: str
    attachments: tuple[Attachment, ...]
    status_text: str
    page_url: str
    has_content: bool


def _int(value: Any) -> int:
    try:
        return max(int(value), 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def view_url(base_url: str, cmid: int) -> str:
    """Moodle page of the assignment, or '' when the module id is unknown."""
    cm = _int(cmid)
    base = _str(base_url).rstrip("/")
    return f"{base}/mod/assign/view.php?id={cm}" if cm and base else ""


def _text(raw: Any, fmt: Any, max_chars: int) -> tuple[str, bool]:
    body = _str(raw)
    if _int(fmt) == _PLAIN_FORMAT:
        body = html.escape(body)
    return html_to_text(body, max_chars)


def _attachment(raw: Any, base_url: str) -> Attachment | None:
    if not isinstance(raw, dict):
        return None
    name = neutralize(_str(raw.get("filename")), flatten=True, limit=_NAME_LIMIT)
    if not name:
        return None
    url = _str(raw.get("fileurl"))
    return Attachment(
        name=name,
        size=_int(raw.get("filesize")),
        mime=_str(raw.get("mimetype")).lower()[:100],
        url=url if same_origin(url, base_url) else "",
        modified_ts=_int(raw.get("timemodified")),
    )


def parse_assignment_item(item: Any, base_url: str, text_max_chars: int) -> AssignDetail:
    """Build an AssignDetail from one ``mod_assign_get_assignments`` assignment dict."""
    item = item if isinstance(item, dict) else {}
    intro, truncated = _text(item.get("intro"), item.get("introformat"), text_max_chars)
    activity, _ = _text(item.get("activity"), item.get("activityformat"), text_max_chars)
    raw_files = item.get("introattachments")
    files = [_attachment(f, base_url) for f in raw_files] if isinstance(raw_files, list) else []
    attachments = tuple(a for a in files if a is not None)
    cmid = _int(item.get("cmid"))
    return AssignDetail(
        assign_id=_int(item.get("id")),
        cmid=cmid,
        course_id=_int(item.get("course")),
        name=neutralize(_str(item.get("name")), flatten=True, limit=_NAME_LIMIT),
        duedate_ts=_int(item.get("duedate")),
        intro_text=intro,
        intro_truncated=truncated,
        activity_text=activity,
        attachments=attachments,
        status_text=STATUS_UNKNOWN,
        page_url=view_url(base_url, cmid),
        has_content=bool(intro or activity or attachments),
    )


def status_text_of(payload: Any) -> str:
    """One plain sentence about the submission, from a submission status payload."""
    if not isinstance(payload, dict) or not payload:
        return STATUS_UNKNOWN
    try:
        text = describe_state(parse_state(payload))
        last = payload.get("lastattempt")
        grading = last.get("gradingstatus") if isinstance(last, dict) else None
        extra = _GRADING.get(grading) if isinstance(grading, str) else None
    except Exception:  # noqa: BLE001 - odd payloads must not break the tool
        return STATUS_UNKNOWN
    return neutralize(f"{text} {extra}" if extra else text, flatten=True, limit=400)


def _with_status(detail: AssignDetail, status: str) -> AssignDetail:
    return AssignDetail(**{**detail.__dict__, "status_text": status})


def find_assignment_item(items: Any, ref: Any) -> dict[str, Any] | None:
    """The assignment dict that ``ref`` points to, or None.

    ``ref`` normally comes from a snapshot task id ``assign:<cmid>``, so it is the
    course module id. Rule: an exact ``cmid`` match wins, then ``id`` (instance id)
    is the fallback. When one item's ``id`` equals another item's ``cmid``, the
    ``cmid`` owner is returned. Non-numeric or non-positive refs match nothing.
    """
    wanted = _int(ref)
    if not wanted or not isinstance(items, list):
        return None
    dicts = [i for i in items if isinstance(i, dict)]
    for key in ("cmid", "id"):
        for i in dicts:
            if _int(i.get(key)) == wanted:
                return i
    return None


async def fetch_detail(
    client: Any, assign_id: int, course_id: int, base_url: str, text_max_chars: int
) -> AssignDetail | None:
    """Detail of one assignment, or None when the course does not list it.

    ``assign_id`` may be a cmid or an instance id (see ``find_assignment_item``);
    the status call always uses the instance id (``detail.assign_id``).

    LMS token and API errors from the assignment list propagate. A failure of the
    separate status call only yields ``status tidak diketahui``, except an invalid
    token, which propagates too.
    """
    items = await client.assignments([int(course_id)])
    item = find_assignment_item(items, assign_id)
    if item is None:
        return None
    detail = parse_assignment_item(item, base_url, text_max_chars)
    try:
        status = status_text_of(await client.submission_status(detail.assign_id))
    except LmsTokenError:
        raise
    except LmsError:
        status = STATUS_UNKNOWN
    return _with_status(detail, status)
