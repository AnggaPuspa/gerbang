"""Course (matkul) helpers: scope, path rules, pagination and callback data.

This module holds the pure parts. Picker UI and I/O are added in later tasks.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, TypeVar

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from app import texts
from app.config import COURSES_BANK
from app.monitor.bridge import list_course_folders
from app.ui import copy, kit

logger = logging.getLogger(__name__)

BANK_FOLDER = COURSES_BANK
PAGE_SIZE = 8
SCOPE_KEY = "active_scope"
CB_PREFIX = "mk"
HUB_PURPOSE = "h"  # picker opened from the Study hub; choosing returns to the hub

T = TypeVar("T")


@dataclass(frozen=True)
class Scope:
    kind: Literal["all", "matkul"] = "all"
    name: str | None = None

    @property
    def label(self) -> str:
        if self.kind == "matkul" and self.name:
            return self.name
        return texts.SCOPE_ALL_LABEL


ALL_SCOPE = Scope("all")


def get_scope(store) -> Scope | None:
    """Return the stored scope, or None when no choice was made or data is bad."""
    raw = store.get_setting(SCOPE_KEY)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("kind") == "all":
        return Scope("all")
    name = data.get("name")
    if data.get("kind") == "matkul" and isinstance(name, str) and name:
        return Scope("matkul", name)
    return None


def set_scope(store, scope: Scope) -> None:
    if scope.kind == "matkul" and scope.name:
        payload = {"kind": "matkul", "name": scope.name}
    else:
        payload = {"kind": "all"}
    store.set_setting(SCOPE_KEY, json.dumps(payload, ensure_ascii=False))


# ---- path rules -----------------------------------------------------------


def _segments(path_or_document_id: str) -> list[str] | None:
    """Segments after the bank folder, or None when outside the bank folder."""
    value = path_or_document_id or ""
    head, sep, rest = value.partition(":")
    if sep and "/" not in head:
        value = rest  # optional "drive:" prefix
    parts = value.split("/")
    if len(parts) < 2 or parts[0] != BANK_FOLDER:
        return None
    return parts[1:]


_SEMESTER_DIR = re.compile(r"^\d{4}-(?:ganjil|genap)$")
HIDDEN_PREFIX = "_"  # folders such as _lms and _materi are bot-managed, not courses


def matkul_of(path_or_document_id: str) -> str | None:
    rest = _segments(path_or_document_id)
    if rest is None or len(rest) < 2 or not rest[0]:
        return None
    if _SEMESTER_DIR.match(rest[0]) and len(rest) >= 3:
        return rest[1]  # courses/<semester>/<matkul>/<file>
    return rest[0]


def is_hidden_name(name: str | None) -> bool:
    """True for bot-managed folders such as ``_lms`` and ``_materi``."""
    return bool(name) and name.startswith(HIDDEN_PREFIX)


def is_hidden_doc(path_or_document_id: str) -> bool:
    """True for documents under ``courses/_*/`` (never study material)."""
    rest = _segments(path_or_document_id)
    return rest is not None and len(rest) >= 2 and rest[0].startswith(HIDDEN_PREFIX)


def in_matkul(document_id: str | None, name: str) -> bool:
    if not document_id:
        return False
    return matkul_of(document_id) == name


def sort_courses(names: Iterable[str]) -> list[str]:
    return sorted(set(names), key=lambda n: (n.casefold(), n))


def page_of(
    items: Sequence[T], page: int, size: int = PAGE_SIZE
) -> tuple[list[T], int, int]:
    """Return (items on page, clamped page index, total pages). Pages are 0-based."""
    total = max(1, -(-len(items) // size))
    page = min(max(page, 0), total - 1)
    return list(items[page * size : (page + 1) * size]), page, total


# ---- callback data --------------------------------------------------------


def course_token(name: str) -> str:
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


@dataclass(frozen=True)
class CallbackAction:
    purpose: str
    action: str
    arg: str = ""


def encode_cb(purpose: str, action: str, arg: str = "") -> str:
    data = f"{CB_PREFIX}:{purpose}:{action}"
    return f"{data}:{arg}" if arg else data


def parse_cb(data: str) -> CallbackAction | None:
    parts = (data or "").split(":", 3)
    if len(parts) < 3 or parts[0] != CB_PREFIX or not parts[1] or not parts[2]:
        return None
    return CallbackAction(parts[1], parts[2], parts[3] if len(parts) == 4 else "")


# ---- course discovery (I/O) -----------------------------------------------


@dataclass(frozen=True)
class CourseFolder:
    name: str
    files: int  # files in bridge.db, any status except deleting
    synced: int


@dataclass(frozen=True)
class CourseList:
    courses: tuple[CourseFolder, ...] = ()
    complete: bool = True  # False when derived from Hindsight (bridge.db unreadable)
    failed: bool = False  # True when both bridge.db and Hindsight failed


async def _courses_from_hindsight(reader) -> tuple[CourseFolder, ...]:
    from app.study.refresher import (
        load_candidates,  # lazy: refresher imports this module
    )

    facts = await load_candidates(reader, BANK_FOLDER)
    counts: dict[str, int] = {}
    for fact in facts:
        name = matkul_of(fact.document_id or "")
        if name is not None and not is_hidden_name(name):
            counts[name] = counts.get(name, 0) + 1
    return tuple(CourseFolder(n, counts[n], counts[n]) for n in sort_courses(counts))


async def load_course_list(settings, reader) -> CourseList:
    """Scan bridge.db in a thread; fall back to Hindsight document IDs. No caching.

    Nothing returned here is ever sent to the Router.
    """
    scan = await asyncio.to_thread(list_course_folders, settings.bridge_db_path, BANK_FOLDER)
    if scan.readable:
        return CourseList(
            tuple(
                CourseFolder(n, scan.courses[n][0], scan.courses[n][1])
                for n in sort_courses(scan.courses)
            )
        )
    try:
        return CourseList(await _courses_from_hindsight(reader), complete=False)
    except Exception as exc:  # HindsightError, BankNotAllowed, network errors
        logger.warning("course list unavailable (%s)", type(exc).__name__)
        return CourseList((), complete=False, failed=True)


def resolve_token(token: str, names: Iterable[str]) -> str | None:
    """Name whose token matches; None when absent or ambiguous."""
    matches = {n for n in names if course_token(n) == token}
    return next(iter(matches)) if len(matches) == 1 else None


# ---- picker UI --------------------------------------------------------------

CHECK = "✓ "


def build_picker(
    course_list: CourseList,
    page: int,
    active: Scope | None,
    purpose: str,
    *,
    note: str | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    """Text and keyboard for one picker page. Pages are 0-based in callback data."""
    names = [c.name for c in course_list.courses]
    shown, page, total = page_of(names, page)

    all_active = active is not None and active.kind == "all"
    rows: list[list[InlineKeyboardButton]] = [
        [
            kit.btn((CHECK if all_active else "") + texts.SCOPE_ALL_LABEL, encode_cb(purpose, "a"))
        ]
    ]
    buttons = [
        InlineKeyboardButton(
            (CHECK if active is not None and active.kind == "matkul" and active.name == n else "")
            + n,
            callback_data=encode_cb(purpose, "c", course_token(n)),
        )
        for n in shown
    ]
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i : i + 2])

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(kit.btn("⬅ Sebelumnya", encode_cb(purpose, "p", str(page - 1))))
    if page < total - 1:
        nav.append(kit.btn("Berikutnya ➡", encode_cb(purpose, "p", str(page + 1))))
    if nav:
        rows.append(nav)
    if purpose == HUB_PURPOSE:
        # picker opened from the Study hub: a way back (nv:st) below the choices
        rows.append([kit.btn(copy.BACK, kit.nv("st"))])

    lines = [texts.MATKUL_PICKER_TITLE.format(page=page + 1, pages=total)]
    if course_list.failed:
        lines.append(texts.MATKUL_LIST_UNREADABLE)
    elif not course_list.complete:
        lines.append(texts.MATKUL_LIST_INCOMPLETE)
    if note:
        lines.insert(0, note)
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _edit(query, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


async def send_picker(update: Update, context: ContextTypes.DEFAULT_TYPE, purpose: str) -> None:
    """Send a fresh picker as a new message (used by /matkul, /quiz, /refresher)."""
    message = update.effective_message
    if message is None:
        return
    data = context.application.bot_data
    course_list = await load_course_list(data["settings"], data["hindsight"])
    text, markup = build_picker(course_list, 0, get_scope(data["store"]), purpose)
    await message.reply_text(text, reply_markup=markup)


async def matkul_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await send_picker(update, context, "s")


def has_pending_files(course_list: CourseList, name: str) -> bool:
    return any(c.name == name and c.files > 0 for c in course_list.courses)


async def matkul_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()  # always first, even for ignored taps
    parsed = parse_cb(query.data or "")
    if parsed is None or parsed.purpose not in ("s", "q", "r", HUB_PURPOSE):
        return
    data = context.application.bot_data
    store = data["store"]
    purpose = parsed.purpose
    course_list = await load_course_list(data["settings"], data["hindsight"])
    active = get_scope(store)

    if parsed.action == "p":
        try:
            requested = int(parsed.arg)
        except ValueError:
            requested = 0
        text, markup = build_picker(course_list, requested, active, purpose)
        await _edit(query, text, markup)
        return

    if parsed.action == "a":
        scope = ALL_SCOPE
    elif parsed.action == "c":
        name = resolve_token(parsed.arg, [c.name for c in course_list.courses])
        if name is None:
            text, markup = build_picker(course_list, 0, active, purpose, note=texts.MATKUL_STALE)
            await _edit(query, text, markup)
            return
        scope = Scope("matkul", name)
    else:
        return

    if purpose == HUB_PURPOSE:
        set_scope(store, scope)
        from app.ui.nav import edit_screen  # lazy: keeps UI imports out of module load
        from app.ui.study_hub import hub_screen

        await edit_screen(query, hub_screen(scope))
        return
    if purpose == "s":
        set_scope(store, scope)
        await _edit(query, texts.MATKUL_ACTIVE_SET.format(label=scope.label))
        return

    await _edit(query, texts.MATKUL_WORKING.format(label=scope.label))
    from app.study.refresher import send_study  # lazy: refresher imports this module

    chat_id = query.message.chat_id if query.message is not None else data["allowed_user_id"]
    status = await send_study(
        context.bot,
        chat_id,
        store,
        data["hindsight"],
        data["router"],
        quiz_only=(purpose == "q"),
        scope=scope,
    )
    if status in ("sent", "ai_unavailable"):
        set_scope(store, scope)
        if status == "sent":
            await _edit(query, texts.MATKUL_ACTIVE_SET.format(label=scope.label))
        else:
            await _edit(query, texts.STUDY_AI_UNAVAILABLE)
    elif status == "no_material":
        if scope.kind == "matkul":
            empty = texts.STUDY_MATKUL_EMPTY.format(label=scope.label)
            if has_pending_files(course_list, scope.name or ""):
                empty += "\n" + texts.STUDY_MATKUL_PENDING.format(label=scope.label)
        else:
            empty = texts.STUDY_NO_MATERIAL
        text, markup = build_picker(course_list, 0, active, purpose, note=empty)
        await _edit(query, text, markup)
    else:  # hindsight_error: existing notice, no picker
        await _edit(query, texts.STUDY_HINDSIGHT_DOWN)
