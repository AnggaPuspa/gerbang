"""Routine UI rendering and callback data (Requirements 11.1, 13.1-13.6, 16.1, 18.2, 34.2-34.5).

Pure module: it builds Telegram HTML text and keyboards as plain rows of
``(label, callback_data)`` pairs, so it needs no network and no clock. Use
``to_inline_markup`` to turn rows into an ``InlineKeyboardMarkup``.

Every untrusted string (names, purposes, bank ids) is escaped here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app import texts
from app.routines.model import BankScope, Routine, RoutineDraft, ScheduleSpec
from app.routines.schedule import (
    format_relative,
    format_schedule,
    next_occurrence,
)
from app.telegram_format import escape_html, split_telegram_html  # noqa: F401  (re-exported)
from app.ui import copy as ui_copy
from app.ui import kit

Button = tuple[str, str]          # (label, callback_data)
Rows = list[list[Button]]

MAX_BUTTONS_PER_ROW = 3
MAX_LABEL_CHARS = 20
CALLBACK_MAX_BYTES = 64
LIST_ENTRY_MAX_LINES = 4
CARD_MAX_LINES = 8
PURPOSE_PREVIEW_CHARS = 120
SAVE_AS_NOTE_LABEL = texts.SESSION_BUTTON_SAVE  # the only label allowed over 20 chars

LIST_STATUS_EMOJI = {"active": "🟢", "paused": "⏸️", "done": "✅"}
NEW_LABEL = ui_copy.ROUTINE_BTN_NEW
# Buttons that get a kit style (the only place routine buttons are styled).
_BUTTON_STYLES = {"rt:new": kit.SUCCESS}
# Styles by callback action: draft Simpan is the main action (primary), delete
# actions are danger, resuming a paused routine is a positive toggle (success).
_ACTION_STYLES = {
    "rd:s": kit.PRIMARY,
    "rt:d": kit.DANGER,
    "rt:dy": kit.DANGER,
    "rt:a": kit.SUCCESS,
}


def _style_for(data: str) -> str | None:
    style = _BUTTON_STYLES.get(data)
    if style is not None:
        return style
    return _ACTION_STYLES.get(":".join(data.split(":")[:2]))

KIND_LABELS = {"agent": "Agent"}  # other kinds show no kind label
EDIT_FIELDS = ("j", "p", "b", "n")
_FIELD_LABELS = {
    "j": texts.ROUTINE_FIELD_SCHEDULE,
    "p": texts.ROUTINE_FIELD_PROMPT,
    "b": texts.ROUTINE_FIELD_BANK,
    "n": texts.ROUTINE_FIELD_NAME,
}
_STATUS_LABELS = {
    "active": texts.ROUTINE_STATUS_ACTIVE,
    "paused": texts.ROUTINE_STATUS_PAUSED,
    "done": texts.ROUTINE_STATUS_DONE,
}


# --------------------------------------------------------------------------
# Callback data
# --------------------------------------------------------------------------

def _checked(data: str) -> str:
    if len(data.encode("ascii")) > CALLBACK_MAX_BYTES:  # pragma: no cover - guard
        raise ValueError("callback data too long")
    return data


def cb_list() -> str:
    return "rt:l"


def cb_new() -> str:
    return "rt:new"


def cb_open(routine_id: int) -> str:
    return _checked(f"rt:o:{int(routine_id)}")


def cb_pause(routine_id: int) -> str:
    return _checked(f"rt:p:{int(routine_id)}")


def cb_activate(routine_id: int) -> str:
    return _checked(f"rt:a:{int(routine_id)}")


def cb_run(routine_id: int) -> str:
    return _checked(f"rt:r:{int(routine_id)}")


def cb_edit_menu(routine_id: int) -> str:
    return _checked(f"rt:e:{int(routine_id)}")


def cb_edit_field(routine_id: int, field: str) -> str:
    if field not in EDIT_FIELDS:
        raise ValueError("unknown edit field")
    return _checked(f"rt:ef:{int(routine_id)}:{field}")


def cb_delete(routine_id: int) -> str:
    return _checked(f"rt:d:{int(routine_id)}")


def cb_delete_confirm(routine_id: int) -> str:
    return _checked(f"rt:dy:{int(routine_id)}")


def cb_draft(action: str, draft_id: str) -> str:
    """``action`` is ``s`` (save), ``e`` (change) or ``x`` (cancel)."""
    if action not in ("s", "e", "x"):
        raise ValueError("unknown draft action")
    if not _DRAFT_ID_RE.fullmatch(draft_id):
        raise ValueError("draft id must be 8 hex characters")
    return _checked(f"rd:{action}:{draft_id}")


@dataclass(frozen=True)
class RoutineCallback:
    prefix: str                     # "rt" or "rd"
    action: str                     # l, new, o, p, a, r, e, ef, d, dy | s, e, x
    routine_id: int | None = None
    field: str | None = None        # ef only
    draft_id: str | None = None     # rd only


_DRAFT_ID_RE = re.compile(r"[0-9a-f]{8}")
_RT_ID_RE = re.compile(r"rt:(o|p|a|r|e|d|dy):([0-9]{1,19})")
_RT_FIELD_RE = re.compile(r"rt:ef:([0-9]{1,19}):([jpbn])")
_RD_RE = re.compile(r"rd:([sex]):([0-9a-f]{8})")


def parse_callback(data: str) -> RoutineCallback | None:
    """Parse a routine callback; ``None`` for anything malformed."""
    if not isinstance(data, str) or not data.isascii():
        return None
    if len(data.encode("ascii")) > CALLBACK_MAX_BYTES:
        return None
    if data == "rt:l":
        return RoutineCallback("rt", "l")
    if data == "rt:new":
        return RoutineCallback("rt", "new")
    m = _RT_ID_RE.fullmatch(data)
    if m:
        return RoutineCallback("rt", m.group(1), routine_id=int(m.group(2)))
    m = _RT_FIELD_RE.fullmatch(data)
    if m:
        return RoutineCallback("rt", "ef", routine_id=int(m.group(1)), field=m.group(2))
    m = _RD_RE.fullmatch(data)
    if m:
        return RoutineCallback("rd", m.group(1), draft_id=m.group(2))
    return None


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _one_line(text: str, limit: int) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) > limit:
        collapsed = collapsed[: limit - 1].rstrip() + "…"
    return collapsed


def scope_text(scope: BankScope) -> str:
    """Escaped Bank_Scope text."""
    if scope.kind == "all":
        return texts.ROUTINE_SCOPE_ALL
    if scope.kind == "list" and scope.banks:
        return ", ".join(escape_html(_one_line(b, 40)) for b in scope.banks)
    return texts.ROUTINE_SCOPE_NONE


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def format_when(target: datetime | None, now: datetime, tz: str) -> str:
    """``Besok 08:00 WITA`` style text; ``-`` when there is no occurrence."""
    if target is None:
        return texts.ROUTINE_NEXT_NONE
    from app.routines.schedule import zone_label

    local = _aware(target).astimezone(ZoneInfo(tz))
    label = format_relative(_aware(target), _aware(now), tz)
    return f"{label} {local.hour:02d}:{local.minute:02d} {zone_label(tz)}"


def chunk_rows(buttons: list[Button], size: int = MAX_BUTTONS_PER_ROW) -> Rows:
    return [buttons[i : i + size] for i in range(0, len(buttons), size)]


def to_buttons(rows: Rows) -> list[list]:
    """Rows of ``(label, callback_data)`` as ``InlineKeyboardButton`` rows.

    Styled buttons (``➕ Baru``) go through ``kit.btn``; the rest stay plain.
    """
    def make(label: str, data: str):
        return kit.btn(label, data, style=_style_for(data))

    return [[make(label, data) for label, data in row] for row in rows]


def to_inline_markup(rows: Rows):
    """Convert rows to a python-telegram-bot ``InlineKeyboardMarkup``."""
    from telegram import InlineKeyboardMarkup

    return InlineKeyboardMarkup(to_buttons(rows))


def session_save_row(callback_data: str) -> list[Button]:
    """The **Simpan sebagai Catatan** button, always alone in its row."""
    return [(SAVE_AS_NOTE_LABEL, callback_data)]


def order_routines(routines: list[Routine]) -> list[Routine]:
    """Active by next occurrence, then paused, then done (ties by id)."""
    far = datetime.max.replace(tzinfo=timezone.utc)

    def key(r: Routine) -> tuple:
        if r.status == "active":
            nxt = _aware(r.next_run_at) if r.next_run_at else far
            return (0, nxt, r.id)
        if r.status == "paused":
            return (1, far, r.id)
        return (2, far, r.id)

    return sorted(routines, key=key)


# --------------------------------------------------------------------------
# List
# --------------------------------------------------------------------------

def render_list_entry(number: int, routine: Routine, now: datetime) -> str:
    """One list entry in 4 lines or fewer."""
    status = _STATUS_LABELS.get(routine.status, routine.status)
    lines = [
        f"<b>{number}. {escape_html(_one_line(routine.name, 60))}</b>",
        escape_html(format_schedule(routine.schedule, now)),
        f"{status} · {scope_text(routine.scope)}",
    ]
    if routine.status == "active":
        lines.append(
            "Berikutnya: " + format_when(routine.next_run_at, now, routine.schedule.tz)
        )
    return "\n".join(lines)


def list_button_label(routine: Routine) -> str:
    """``🟢 name`` / ``⏸️ name`` / ``✅ name``, at most 20 characters.

    The emoji prefix stays; a long name is cut and ends with an ellipsis.
    """
    prefix = LIST_STATUS_EMOJI.get(routine.status, "") + " "
    name = " ".join((routine.name or "").split()) or "?"
    room = MAX_LABEL_CHARS - len(prefix)
    if len(name) > room:
        name = name[: room - 1].rstrip() + "…"
    return prefix + name


def render_list(routines: list[Routine], now: datetime) -> tuple[str, Rows]:
    """The ``/routine`` list message and its buttons.

    One labeled button per routine (rows of 3), then ``➕ Baru`` alone in the last row.
    """
    new_row: Rows = [[(NEW_LABEL, cb_new())]]
    if not routines:
        return escape_html(texts.ROUTINE_LIST_EMPTY), new_row
    ordered = order_routines(routines)
    parts = [escape_html(texts.ROUTINE_LIST_HEADER)]
    buttons: list[Button] = []
    for number, routine in enumerate(ordered, start=1):
        parts.append(render_list_entry(number, routine, now))
        buttons.append((list_button_label(routine), cb_open(routine.id)))
    return "\n\n".join(parts), chunk_rows(buttons) + new_row


# --------------------------------------------------------------------------
# Cards
# --------------------------------------------------------------------------

def render_routine_card(routine: Routine, now: datetime) -> tuple[str, Rows]:
    """Routine card (at most 8 lines) and its action keyboard."""
    status = _STATUS_LABELS.get(routine.status, routine.status)
    lines = [
        f"<b>{escape_html(_one_line(routine.name, 60))}</b>",
        escape_html(format_schedule(routine.schedule, now)),
    ]
    if routine.purpose.strip():
        lines.append(escape_html(_one_line(routine.purpose, PURPOSE_PREVIEW_CHARS)))
    if routine.kind == "agent":
        lines.append(f"Jenis: {KIND_LABELS['agent']}")
    else:
        lines.append(f"Bank: {scope_text(routine.scope)}")
    lines.append(f"Status: {status}")
    if routine.status == "active":
        lines.append(
            "Berikutnya: " + format_when(routine.next_run_at, now, routine.schedule.tz)
        )
    return "\n".join(lines), routine_card_keyboard(routine)


def routine_card_keyboard(routine: Routine) -> Rows:
    first: list[Button] = []
    if routine.status == "active":
        first.append((texts.ROUTINE_BUTTON_PAUSE, cb_pause(routine.id)))
    elif routine.status == "paused":
        first.append((texts.ROUTINE_BUTTON_ACTIVATE, cb_activate(routine.id)))
    first.append((texts.ROUTINE_BUTTON_RUN_NOW_FULL, cb_run(routine.id)))
    rows = [first]
    rows.append(
        [
            (texts.ROUTINE_BUTTON_EDIT, cb_edit_menu(routine.id)),
            (texts.ROUTINE_BUTTON_DELETE, cb_delete(routine.id)),
            (texts.ROUTINE_BUTTON_BACK, cb_list()),
        ]
    )
    return rows


def render_draft_card(draft: RoutineDraft, now: datetime) -> tuple[str, Rows]:
    """Draft card (at most 8 lines) with Simpan, Ubah and Batal."""
    first = _first_occurrence(draft.schedule, now)
    lines = [
        f"<b>{escape_html(texts.ROUTINE_DRAFT_HEADER)}</b>",
        f"Nama: {escape_html(_one_line(draft.name, 60))}",
        escape_html(format_schedule(draft.schedule, now)),
    ]
    if draft.purpose.strip():
        lines.append(f"Isi: {escape_html(_one_line(draft.purpose, PURPOSE_PREVIEW_CHARS))}")
    lines.append(f"Bank: {scope_text(draft.scope)}")
    lines.append("Pertama: " + format_when(first, now, draft.schedule.tz))
    rows = [
        [
            (texts.ROUTINE_BUTTON_SAVE, cb_draft("s", draft.id)),
            (texts.ROUTINE_BUTTON_EDIT, cb_draft("e", draft.id)),
            (texts.ROUTINE_BUTTON_CANCEL, cb_draft("x", draft.id)),
        ]
    ]
    return "\n".join(lines), rows


def _first_occurrence(spec: ScheduleSpec, now: datetime) -> datetime | None:
    return next_occurrence(spec, _aware(now))


# --------------------------------------------------------------------------
# Edit menu and delete confirmation
# --------------------------------------------------------------------------

def edit_fields_for(kind: str) -> list[str]:
    """Field codes offered for a routine kind (Requirement 16.1)."""
    fields = ["j"]
    if kind in ("reminder", "memory", "agent"):
        fields.append("p")
    if kind == "memory":
        fields.append("b")
    fields.append("n")
    return fields


def render_edit_menu(routine: Routine) -> tuple[str, Rows]:
    buttons = [
        (_FIELD_LABELS[f], cb_edit_field(routine.id, f)) for f in edit_fields_for(routine.kind)
    ]
    rows = chunk_rows(buttons)
    rows.append([(texts.ROUTINE_BUTTON_BACK, cb_open(routine.id))])
    text = f"<b>{escape_html(_one_line(routine.name, 60))}</b>\n{escape_html(texts.ROUTINE_EDIT_MENU_HEADER)}"
    return text, rows


def current_value_text(routine: Routine, field: str, now: datetime) -> str:
    """Escaped current value of a field, shown in its Edit_Prompt."""
    if field == "j":
        return escape_html(format_schedule(routine.schedule, now))
    if field == "p":
        return escape_html(_one_line(routine.purpose, 300))
    if field == "b":
        return scope_text(routine.scope)
    return escape_html(_one_line(routine.name, 60))


def render_edit_prompt(routine: Routine, field: str, now: datetime) -> str:
    label = _FIELD_LABELS[field]
    return (
        f"<b>{escape_html(label)}</b> sekarang: {current_value_text(routine, field, now)}\n"
        f"{escape_html(texts.ROUTINE_EDIT_PROMPT)}"
    )


def render_delete_confirm(routine: Routine) -> tuple[str, Rows]:
    text = f"<b>{escape_html(_one_line(routine.name, 60))}</b>\n{escape_html(texts.ROUTINE_CONFIRM_DELETE)}"
    rows = [
        [
            (texts.ROUTINE_BUTTON_CONFIRM_DELETE, cb_delete_confirm(routine.id)),
            (texts.ROUTINE_BUTTON_CANCEL, cb_open(routine.id)),
        ]
    ]
    return text, rows
