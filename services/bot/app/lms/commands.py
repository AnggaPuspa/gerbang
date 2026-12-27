"""Telegram handlers: /jadwal, /tugas, /materi, /lms. They open the LMS hub Screens, no LLM."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import ContextTypes

from app import texts
from app.drive.reader import DriveReader
from app.lms import views
from app.lms.format import LOCAL_TZ, format_date
from app.lms.notify import SNOOZE_KEY
from app.lms.sync import STATUS_OK, STATUS_PAUSED, LmsSync
from app.tz import tz_label
from app.ui import lms_hub
from app.ui.nav import send_screen
from app.uploads.folder_choice import refs_for_courses
from app.uploads.legacy_folders import legacy_report

logger = logging.getLogger(__name__)

DEFAULT_SNOOZE_HOURS = 8
MAX_SNOOZE_HOURS = 24 * 14
_CMD_RE = re.compile(r"^/\w+(?:@\w+)?\s*", re.IGNORECASE)


def command_args(text: str) -> str:
    return _CMD_RE.sub("", (text or "").strip(), count=1).strip()


def _now(context: ContextTypes.DEFAULT_TYPE) -> datetime:
    clock = context.application.bot_data.get("clock")
    return clock.now() if clock is not None else datetime.now(timezone.utc)


async def _reply(update: Update, text: str) -> None:
    if update.effective_message is not None:
        await update.effective_message.reply_text(text)


def _sync(context: ContextTypes.DEFAULT_TYPE) -> LmsSync | None:
    return context.application.bot_data.get("lms_sync")


async def jadwal_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sync = _sync(context)
    if sync is None:
        await _reply(update, texts.LMS_DISABLED)
        return
    arg = command_args(update.effective_message.text if update.effective_message else "")
    if views.parse_jadwal_arg(arg, _now(context).astimezone(LOCAL_TZ)) is None:
        await _reply(update, texts.JADWAL_USAGE)
        return
    if update.effective_message is not None:
        ctx = lms_hub.make_ctx(update, context)
        await send_screen(update.effective_message, lms_hub.jadwal_screen(ctx, arg))


async def tugas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sync = _sync(context)
    if sync is None:
        await _reply(update, texts.LMS_DISABLED)
        return
    if update.effective_message is not None:
        ctx = lms_hub.make_ctx(update, context)
        await send_screen(update.effective_message, lms_hub.tugas_screen(ctx))


async def materi_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sync = _sync(context)
    if sync is None:
        await _reply(update, texts.LMS_DISABLED)
        return
    query = command_args(update.effective_message.text if update.effective_message else "")
    if update.effective_message is not None:
        ctx = lms_hub.make_ctx(update, context)
        result = lms_hub.materi_search_screen(ctx, query) if query else lms_hub.materi_screen(ctx)
        await send_screen(update.effective_message, result)

def _format_ts(ts: int) -> str:
    local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(LOCAL_TZ)
    return f"{format_date(local)} {local:%H:%M}"


def format_lms_status(sync: LmsSync, now_ts: int) -> str:
    store, cfg = sync.store, sync.config
    lines = [texts.LMS_STATUS_HEADER]
    last = store.get_state("last_sync_ts")
    if last and last.isdigit():
        status = store.get_state("last_status") or "-"
        lines.append(
            texts.LMS_STATUS_LINE_SYNC.format(when=_format_ts(int(last)) + f" {tz_label()}", status=status)
        )
    else:
        lines.append(texts.LMS_STATUS_NEVER)
    lines.append(
        texts.LMS_STATUS_COUNTS.format(
            courses=len(store.list_courses()),
            assignments=len(store.list_assignments()),
            schedule=len(store.list_schedule()),
            materials=len(store.list_materials()),
        )
    )
    ka = store.get_state("keepalive_ts")
    if not cfg.keepalive_enabled:
        lines.append(texts.LMS_STATUS_KEEPALIVE_OFF)
    elif ka and ka.isdigit():
        lines.append(
            texts.LMS_STATUS_KEEPALIVE.format(
                when=_format_ts(int(ka)) + f" {tz_label()}",
                status=store.get_state("keepalive_status") or "-",
            )
        )
    else:
        lines.append(texts.LMS_STATUS_KEEPALIVE_NEVER)
    snooze = store.get_state(SNOOZE_KEY)
    if snooze and snooze.isdigit() and int(snooze) > now_ts:
        lines.append(texts.LMS_STATUS_SNOOZE.format(when=_format_ts(int(snooze))))
    else:
        lines.append(
            texts.LMS_STATUS_NOT_SNOOZED.format(start=cfg.quiet_start, end=cfg.quiet_end)
        )
    lines.append(
        texts.LMS_STATUS_MATERI.format(
            mode="unduh otomatis" if cfg.materi_download_enabled else "hanya dicatat"
        )
    )
    if store.get_state("last_status") == "token_error" or store.get_state("paused_token_fp"):
        lines.append(texts.LMS_STATUS_PAUSED)
    return "\n".join(lines)


MAX_FOLDER_LINES = 20


async def _folder_report(context: ContextTypes.DEFAULT_TYPE, sync: LmsSync) -> str:
    """Read-only list of legacy flat course folders. Nothing is moved or changed."""
    settings = context.application.bot_data.get("settings")
    root = getattr(settings, "drive_root_dir", "")
    if not root:
        return texts.LMS_FOLDER_OFF
    reader = DriveReader(root, send_max_bytes=1)
    rows = await asyncio.to_thread(sync.store.list_courses)
    refs = refs_for_courses(rows, _now(context))
    pairs = await asyncio.to_thread(legacy_report, reader, refs)
    if not pairs:
        return texts.LMS_FOLDER_NONE
    lines = [
        texts.LMS_FOLDER_LINE.format(old=old, new=new) if new
        else texts.LMS_FOLDER_LINE_NO_TARGET.format(old=old)
        for old, new in pairs[:MAX_FOLDER_LINES]
    ]
    return "\n".join([texts.LMS_FOLDER_HEAD, *lines, texts.LMS_FOLDER_TAIL])


async def lms_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sync = _sync(context)
    if sync is None:
        await _reply(update, texts.LMS_DISABLED)
        return
    arg = command_args(update.effective_message.text if update.effective_message else "")
    parts = arg.lower().split()
    now_ts = int(_now(context).timestamp())
    if not parts:
        if update.effective_message is not None:
            await send_screen(update.effective_message, lms_hub.hub_screen(lms_hub.make_ctx(update, context)))
    elif parts[0] == "sync":
        await _reply(update, texts.LMS_SYNC_STARTED)
        result = await sync.run_once()
        if result.status == STATUS_OK:
            done = texts.LMS_SYNC_DONE.format(
                courses=result.courses, assignments=result.assignments, schedule=result.schedule
            )
            if getattr(result, "folders", ""):
                done += "\n" + result.folders
            await _reply(update, done)
        elif result.status == STATUS_PAUSED:
            await _reply(update, texts.LMS_STATUS_PAUSED)
        else:
            await _reply(update, texts.LMS_SYNC_FAILED.format(status=result.status))
    elif parts[0] == "folder":
        await _reply(update, await _folder_report(context, sync))
    elif parts[0] in ("jeda", "snooze"):
        hours = DEFAULT_SNOOZE_HOURS
        if len(parts) > 1:
            if not parts[1].isdigit() or not 1 <= int(parts[1]) <= MAX_SNOOZE_HOURS:
                await _reply(update, texts.LMS_USAGE)
                return
            hours = int(parts[1])
        until = now_ts + hours * 3600
        sync.store.set_state(SNOOZE_KEY, str(until))
        await _reply(update, texts.LMS_SNOOZE_SET.format(hours=hours, when=_format_ts(until)))
    elif parts[0] in ("lanjut", "aktif", "resume"):
        sync.store.delete_state(SNOOZE_KEY)
        await _reply(update, texts.LMS_SNOOZE_CLEARED)
    else:
        await _reply(update, texts.LMS_USAGE)
