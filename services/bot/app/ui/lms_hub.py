"""LMS hub screens (``nv:lm...``) and the LMS search prompt.

Callback map (segments after ``nv:``):

    lm            hub
    lm:t          tugas
    lm:j[:0|1|2]  jadwal today / tomorrow / week
    lm:m          materi (recent)
    lm:ms         ask for a materi keyword (ForceReply prompt, kind ``lms_search``)
    lm:sy         sync now
    lm:z[:3|8|24] snooze menu / apply a snooze
    lm:zc         resume notifications

Notice buttons (``ln:``, handled by ``ln_callback``):

    ln:t          edit the notice into the tugas screen (back to the hub)
    ln:z3         snooze 3 hours and replace the keyboard with a resume line

The commands in ``app/lms/commands.py`` reuse the public ``*_screen`` builders so a command
and a button show the same data. Logs hold exception type names only.
"""
from __future__ import annotations

import asyncio
import dataclasses
import html
import logging
from datetime import datetime, timezone
from typing import Any

from app import texts
from app.lms import views
from app.lms.format import LOCAL_TZ
from app.lms.materials import search_materials
from app.lms.notify import SNOOZE_KEY
from app.lms.sync import STATUS_OK, STATUS_PAUSED
from app.tz import tz_label
from app.ui import copy, kit
from app.ui.nav import Screen, UiContext, edit_screen, screen, send_screen
from app.ui.prompts import ask_for_input, register_prompt_handler

log = logging.getLogger(__name__)

LOCK_KEY = "lms_sync_lock"
PROMPT_KIND = "lms_search"
LN_PATTERN = r"^ln:"
NOTICE_SNOOZE_HOURS = 3
SNOOZE_CHOICES = (3, 8, 24)
EXPANDABLE_AFTER_LINES = 15
MAX_BODY_CHARS = 3500
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
_JADWAL_ARGS = {"0": "hari ini", "1": "besok", "2": "minggu"}

HUB = kit.nv("lm")
HOME = kit.nv("h")


# --- small helpers ------------------------------------------------------------


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _sync(ctx: UiContext) -> Any:
    return ctx.bot_data.get("lms_sync") if ctx.bot_data is not None else None


def _now_ts(ctx: UiContext) -> int:
    return int(ctx.now.timestamp())


def _local(ctx: UiContext) -> datetime:
    return ctx.now.astimezone(LOCAL_TZ)


def _fmt_ts(ts: int, today: datetime | None = None) -> str:
    """``HH:MM`` for today, ``D Mon HH:MM`` for another day (configured zone)."""
    local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(LOCAL_TZ)
    if today is not None and local.date() == today.date():
        return f"{local:%H:%M}"
    return f"{local.day} {_MONTHS[local.month - 1]} {local:%H:%M}"


def _nav_rows(back: str = HUB) -> list[list[Any]]:
    return [[kit.btn(copy.BACK, back), kit.btn(copy.MENU, HOME)]]


def _sync_button() -> list[Any]:
    return [kit.btn(copy.LMS_BTN_SYNC, kit.nv("lm", "sy"))]


def _disabled_screen() -> Screen:
    return Screen(_esc(texts.LMS_DISABLED), [[kit.btn(copy.MENU, HOME)]])


def _list_text(text: str) -> str:
    """Bold first line; long lists go inside an expandable quote. All text is escaped."""
    lines = text.split("\n")
    if len(lines) == 1:
        return _esc(lines[0])
    head, rest = lines[0], lines[1:]
    body: list[str] = []
    size = 0
    for line in rest:
        size += len(line) + 1
        if size > MAX_BODY_CHARS:
            break
        body.append(line)
    body_html = _esc("\n".join(body))
    if len(lines) > EXPANDABLE_AFTER_LINES:
        body_html = f"<blockquote expandable>{body_html}</blockquote>"
    return f"<b>{_esc(head)}</b>\n{body_html}"


def _snooze_until(sync: Any, now_ts: int) -> int | None:
    raw = sync.store.get_state(SNOOZE_KEY)
    if raw and raw.isdigit() and int(raw) > now_ts:
        return int(raw)
    return None


def _has_data(sync: Any) -> bool:
    return sync.store.get_state("last_ok_ts") is not None


def _fresh(ctx: UiContext) -> UiContext:
    clock = ctx.bot_data.get("clock") if ctx.bot_data is not None else None
    if clock is None:
        return ctx
    try:
        return dataclasses.replace(ctx, now=clock.now())
    except Exception as exc:  # noqa: BLE001 - keep the old time
        log.warning("clock failed: %s", type(exc).__name__)
        return ctx


# --- hub ----------------------------------------------------------------------


def hub_screen(ctx: UiContext, note: str | None = None) -> Screen:
    """The hub. ``note`` is an optional extra plain line (for example a sync result)."""
    sync = _sync(ctx)
    if sync is None:
        return _disabled_screen()
    store = sync.store
    now_ts = _now_ts(ctx)
    summary: list[str] = []
    last = store.get_state("last_sync_ts")
    if last and last.isdigit():
        raw_status = store.get_state("last_status") or "-"
        status = copy.LMS_STATUS_FRIENDLY.get(raw_status, raw_status)
        when = _fmt_ts(int(last)) + f" {tz_label()}"
        summary.append(copy.LMS_HUB_SYNC_LINE.format(when=when, status=status))
    else:
        summary.append(copy.LMS_HUB_SYNC_NEVER)
    if _has_data(sync) or store.list_courses():
        summary.append(
            copy.LMS_HUB_COUNTS.format(
                tasks=len(views.pending_assignments(store, now_ts)),
                courses=len(store.list_courses()),
                materials=len(store.list_materials()),
            )
        )
    else:
        summary.append(texts.LMS_NO_DATA)
    if store.get_state("last_status") == "token_error" or store.get_state("paused_token_fp"):
        summary.append(texts.LMS_STATUS_PAUSED)
    if note:
        summary.append(note)
    until = _snooze_until(sync, now_ts)
    if until is not None:
        notif = copy.LMS_HUB_NOTIF_SNOOZED.format(when=_fmt_ts(until, _local(ctx)))
    else:
        notif = copy.LMS_HUB_NOTIF_ON
    text = f"<b>{_esc(copy.LMS_HUB_TITLE)}</b>\n{_esc(chr(10).join(summary))}\n<i>{_esc(notif)}</i>"
    if until is not None:
        toggle = kit.btn(copy.LMS_BTN_RESUME, kit.nv("lm", "zc"), style=kit.SUCCESS)
    else:
        toggle = kit.btn(copy.LMS_BTN_SNOOZE, kit.nv("lm", "z"))
    rows = [
        [
            kit.btn(copy.LMS_BTN_TUGAS, kit.nv("lm", "t")),
            kit.btn(copy.LMS_BTN_JADWAL, kit.nv("lm", "j")),
            kit.btn(copy.LMS_BTN_MATERI, kit.nv("lm", "m")),
        ],
        [kit.btn(copy.LMS_BTN_SYNC_NOW, kit.nv("lm", "sy"), style=kit.PRIMARY), toggle],
        [kit.btn(copy.BACK, HOME)],
    ]
    return Screen(text, rows)


# --- tabs ---------------------------------------------------------------------


def tugas_screen(ctx: UiContext) -> Screen:
    sync = _sync(ctx)
    if sync is None:
        return _disabled_screen()
    if not _has_data(sync):
        return Screen(_esc(texts.LMS_NO_DATA), [_sync_button(), *_nav_rows()])
    text = views.format_tugas(sync.store, _now_ts(ctx))
    return Screen(_list_text(text), _nav_rows())


def _jadwal_filter_row() -> list[Any]:
    return [
        kit.btn(copy.LMS_BTN_TODAY, kit.nv("lm", "j", "0")),
        kit.btn(copy.LMS_BTN_TOMORROW, kit.nv("lm", "j", "1")),
        kit.btn(copy.LMS_BTN_WEEK, kit.nv("lm", "j", "2")),
    ]


def jadwal_screen(ctx: UiContext, arg: str = "") -> Screen:
    """Schedule for ``arg`` (same forms as ``/jadwal``). An unknown arg gives the usage text."""
    sync = _sync(ctx)
    if sync is None:
        return _disabled_screen()
    if not sync.store.list_schedule():
        return Screen(_esc(copy.LMS_JADWAL_EMPTY), [_sync_button(), *_nav_rows()])
    text = views.format_jadwal(sync.store, arg, _local(ctx))
    return Screen(_list_text(text), [_jadwal_filter_row(), *_nav_rows()])


def _materi_rows(sync: Any) -> list:
    return sync.store.list_materials()[: views.MAX_MATERI_LINES]


def materi_screen(ctx: UiContext) -> Screen:
    sync = _sync(ctx)
    if sync is None:
        return _disabled_screen()
    rows = _materi_rows(sync)
    text = _list_text(views.format_materi(rows, ""))
    keyboard: list[list[Any]] = [[kit.btn(copy.LMS_BTN_SEARCH, kit.nv("lm", "ms"))]]
    if not rows:
        keyboard[0].append(kit.btn(copy.LMS_BTN_SYNC, kit.nv("lm", "sy")))
    return Screen(text, [*keyboard, *_nav_rows()])


def materi_search_screen(ctx: UiContext, query: str) -> Screen:
    """Search result (same data as ``/materi <query>``). An empty query gives the recent list."""
    sync = _sync(ctx)
    if sync is None:
        return _disabled_screen()
    query = query.strip()
    if not query:
        return materi_screen(ctx)
    matched = search_materials(sync.store.list_materials(), query)
    text = _list_text(views.format_materi(matched, query))
    return Screen(text, _nav_rows(kit.nv("lm", "m")))


def snooze_menu_screen() -> Screen:
    choices = [
        kit.btn(copy.LMS_BTN_HOURS.format(hours=h), kit.nv("lm", "z", str(h)))
        for h in SNOOZE_CHOICES
    ]
    return Screen(copy.LMS_SNOOZE_MENU, [choices, *_nav_rows()])


# --- sync ---------------------------------------------------------------------


def _result_line(result: Any) -> str:
    status = getattr(result, "status", "error")
    if status == STATUS_OK:
        line = texts.LMS_SYNC_DONE.format(
            courses=result.courses, assignments=result.assignments, schedule=result.schedule
        )
        folders = getattr(result, "folders", "")
        return f"{line}\n{folders}" if isinstance(folders, str) and folders else line
    if status == STATUS_PAUSED:
        return texts.LMS_STATUS_PAUSED
    return texts.LMS_SYNC_FAILED.format(status=copy.LMS_STATUS_FRIENDLY.get(status, status))


async def _show_running(ctx: UiContext) -> None:
    """Replace the tapped message with a short 'running' text (no keyboard). Fails soft."""
    message = ctx.message
    if message is None or not hasattr(message, "edit_text"):
        return
    try:
        await message.edit_text(texts.LMS_SYNC_STARTED, parse_mode=None)
    except Exception as exc:  # noqa: BLE001 - cosmetic only
        log.warning("running notice failed: %s", type(exc).__name__)


async def sync_screen(ctx: UiContext) -> Screen:
    """Run one sync behind the shared lock and return the hub with the result line."""
    sync = _sync(ctx)
    if sync is None:
        return _disabled_screen()
    lock = ctx.bot_data.get(LOCK_KEY)
    if lock is None:
        lock = asyncio.Lock()
        ctx.bot_data[LOCK_KEY] = lock
    if lock.locked():
        return hub_screen(ctx, note=copy.LMS_SYNC_RUNNING)
    async with lock:
        await _show_running(ctx)
        try:
            line = _result_line(await sync.run_once())
        except Exception as exc:  # noqa: BLE001 - run_once should not raise, stay safe
            log.warning("lms sync failed: %s", type(exc).__name__)
            line = texts.LMS_SYNC_FAILED.format(status="error")
    try:
        return hub_screen(_fresh(ctx), note=line)
    except Exception as exc:  # noqa: BLE001 - never leave the 'running' message without buttons
        log.warning("hub render failed: %s", type(exc).__name__)
        return Screen(_esc(line), _nav_rows(HOME))


# --- registered screens ---------------------------------------------------------


@screen("lm")
async def _lm(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    if _sync(ctx) is None:
        return _disabled_screen()
    action = args[0] if args else ""
    rest = args[1:]
    if action == "":
        return hub_screen(ctx)
    if action == "t":
        return tugas_screen(ctx)
    if action == "j":
        return jadwal_screen(ctx, _JADWAL_ARGS.get(rest[0] if rest else "0", "hari ini"))
    if action == "m":
        return materi_screen(ctx)
    if action == "ms":
        return await _ask_search(ctx)
    if action == "sy":
        return await sync_screen(ctx)
    if action == "z":
        return _snooze(ctx, rest)
    if action == "zc":
        _sync(ctx).store.delete_state(SNOOZE_KEY)
        return hub_screen(ctx)
    return hub_screen(ctx)


def _snooze(ctx: UiContext, rest: tuple[str, ...]) -> Screen:
    if not rest:
        return snooze_menu_screen()
    if not rest[0].isdigit() or int(rest[0]) not in SNOOZE_CHOICES:
        return snooze_menu_screen()
    until = _now_ts(ctx) + int(rest[0]) * 3600
    _sync(ctx).store.set_state(SNOOZE_KEY, str(until))
    return hub_screen(ctx)


async def _ask_search(ctx: UiContext) -> Screen:
    store = ctx.bot_data.get("store") if ctx.bot_data is not None else None
    await ask_for_input(
        ctx.bot,
        ctx.chat_id,
        copy.LMS_SEARCH_PROMPT,
        PROMPT_KIND,
        "",
        copy.LMS_SEARCH_PLACEHOLDER,
        store=store,
        now=ctx.now,
    )
    return materi_screen(ctx)


# --- prompt handler ---------------------------------------------------------------


def make_ctx(update: Any, context: Any, now: datetime | None = None) -> UiContext:
    """UiContext for a command or prompt reply (no callback query involved)."""
    bot_data = context.application.bot_data
    message = getattr(update, "effective_message", None)
    if now is None:
        clock = bot_data.get("clock")
        now = clock.now() if clock is not None else datetime.now(timezone.utc)
    return UiContext(
        bot_data=bot_data,
        bot=getattr(context, "bot", None),
        now=now,
        chat_id=getattr(message, "chat_id", None),
        message=message,
    )


async def lms_search_handler(update: Any, context: Any, ref: str) -> None:
    """Reply to a ``lms_search`` prompt with the search result as a new message."""
    message = getattr(update, "effective_message", None)
    if message is None:
        return
    ctx = make_ctx(update, context)
    result = materi_search_screen(ctx, message.text or "")
    await send_screen(message, result)


register_prompt_handler(PROMPT_KIND, lms_search_handler)


# --- LMS notice buttons (ln:) -------------------------------------------------------


async def _answer(query: Any, text: str | None = None) -> None:
    try:
        await query.answer(text) if text else await query.answer()
    except Exception as exc:  # noqa: BLE001 - e.g. query too old
        log.warning("answer failed: %s", type(exc).__name__)


def _notice_ctx(query: Any, context: Any) -> UiContext:
    bot_data = getattr(context, "bot_data", None)
    now = datetime.now(timezone.utc)
    clock = bot_data.get("clock") if bot_data is not None else None
    if clock is not None:
        try:
            now = clock.now()
        except Exception as exc:  # noqa: BLE001 - keep wall-clock time
            log.warning("clock failed: %s", type(exc).__name__)
    message = getattr(query, "message", None)
    chat_id = getattr(message, "chat_id", None)
    if chat_id is None:
        chat_id = getattr(getattr(message, "chat", None), "id", None)
    return UiContext(
        bot_data=bot_data,
        bot=getattr(context, "bot", None),
        now=now,
        chat_id=chat_id,
        message=message,
    )


def _snoozed_notice(ctx: UiContext, until_ts: int) -> Screen:
    """The notice text as it was, plus an italic resume line, with no keyboard."""
    old = getattr(ctx.message, "text", None) or ""
    local = datetime.fromtimestamp(until_ts, tz=timezone.utc).astimezone(LOCAL_TZ)
    when = f"{local:%H:%M}"
    line = f"<i>{_esc(copy.LMS_NOTICE_SNOOZE_LINE.format(when=when))}</i>"
    text = f"{_esc(old)}\n{line}" if old else line
    return Screen(text, [])


async def ln_callback(update: Any, context: Any) -> None:
    """Handle ``ln:`` taps on LMS notices. Answers the query once and never raises.

    ``ln:t`` edits the notice into the tugas screen. ``ln:z3`` snoozes notices for
    3 hours and keeps the notice text with a resume line and no keyboard. Unknown
    data or a disabled LMS gives a toast and leaves the message unchanged.
    """
    query = getattr(update, "callback_query", None)
    if query is None:
        return
    try:
        data = query.data or ""
        if data not in ("ln:t", "ln:z3"):
            await _answer(query, copy.STALE_BUTTON)
            return
        ctx = _notice_ctx(query, context)
        sync = _sync(ctx)
        if sync is None:
            await _answer(query, copy.LMS_NOTICE_DISABLED)
            return
        try:
            if data == "ln:t":
                built = tugas_screen(ctx)
                toast = None
            else:
                until = _now_ts(ctx) + NOTICE_SNOOZE_HOURS * 3600
                sync.store.set_state(SNOOZE_KEY, str(until))
                built = _snoozed_notice(ctx, until)
                toast = copy.LMS_NOTICE_SNOOZE_TOAST
        except Exception as exc:  # noqa: BLE001 - builder errors become a toast
            log.warning("notice action failed: %s", type(exc).__name__)
            await _answer(query, copy.BUTTON_ERROR)
            return
        await _answer(query, toast)
        await edit_screen(query, built)
    except Exception as exc:  # noqa: BLE001 - last resort, handlers must not raise
        log.warning("ln_callback failed: %s", type(exc).__name__)
