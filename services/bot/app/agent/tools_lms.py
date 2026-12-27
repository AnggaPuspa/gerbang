"""Native LMS tools for the personal agent.

They read the local ``LmsStore`` that the sync already fills. They never call Moodle and
never start a sync. Output is plain text, dates are absolute with weekday and the configured time zone.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app import texts
from app.agent import copy as agent_copy
from app.agent.tools import Risk, Tool, ToolContext
from app.lms import views
from app.lms.format import LOCAL_TZ, format_date, format_deadline, to_local
from app.lms.materials import search_materials
from app.lms.notify import SNOOZE_KEY
from app.tz import tz_label
from app.ui import copy as ui_copy

DISABLED = "LMS belum diaktifkan."
NO_DATA = "Belum ada data LMS, sync dulu."
NO_TASKS = "Tidak ada tugas pending."
MAX_MATERI = 10
MAX_TASKS = views.MAX_TASK_LINES
GROUP = "lms"


def _sync(ctx: ToolContext) -> Any:
    return ctx.bot_data.get("lms_sync") if ctx.bot_data is not None else None


def _now_ts(ctx: ToolContext) -> int:
    return int(ctx.now.timestamp())


def _local(ctx: ToolContext) -> datetime:
    return ctx.now.astimezone(LOCAL_TZ)


def _has_data(sync: Any) -> bool:
    return sync.store.get_state("last_ok_ts") is not None


def _gate(ctx: ToolContext) -> tuple[Any, str | None]:
    """Return (sync, None) when usable, else (None, explanation)."""
    sync = _sync(ctx)
    if sync is None:
        return None, DISABLED
    if not _has_data(sync):
        return None, NO_DATA
    return sync, None


def _stamp(ts: int) -> str:
    local = to_local(ts)
    return f"{format_date(local)} {local:%H:%M} {tz_label(local)}"


def _arg_text(args: dict, key: str) -> str:
    value = args.get(key)
    return value.strip() if isinstance(value, str) else ""


# ------------------------------------------------------------------ jadwal

async def _jadwal(ctx: ToolContext, args: dict) -> str:
    sync, msg = _gate(ctx)
    if msg:
        return msg
    arg = _arg_text(args, "day") or "hari ini"
    local = _local(ctx)
    parsed = views.parse_jadwal_arg(arg, local)
    if parsed is None:
        return "Hari tidak dikenal. Pakai: hari ini, besok, minggu, atau nama hari (Senin..Minggu)."
    body = views.format_jadwal(sync.store, arg, local)
    kind, day = parsed
    if kind == "week":
        head = f"Sekarang: {format_date(local)} ({tz_label(local)}). Jadwal berulang tiap minggu."
    else:
        assert day is not None
        target = local + timedelta(days=(day - local.weekday()) % 7)
        head = f"Tanggal: {format_date(target)} ({tz_label(target)})"
    return f"{head}\n{body}"


# ------------------------------------------------------------------- tugas

async def _tugas(ctx: ToolContext, args: dict) -> str:
    sync, msg = _gate(ctx)
    if msg:
        return msg
    now_ts = _now_ts(ctx)
    items = views.pending_assignments(sync.store, now_ts)
    within = args.get("within_days")
    if isinstance(within, int) and not isinstance(within, bool):
        limit = now_ts + within * 86400
        items = [a for a in items if a.deadline_ts <= limit]
        if not items:
            return f"{NO_TASKS} (dalam {within} hari ke depan)"
    elif not items:
        return NO_TASKS
    lines = [texts.TUGAS_HEADER.format(count=len(items))]
    for a in items[:MAX_TASKS]:
        lines.append(
            texts.TUGAS_ITEM.format(
                name=a.name,
                course=a.course_name or "-",
                deadline=format_deadline(a.deadline_ts),
                left=views.time_left(a.deadline_ts, now_ts),
            )
        )
    if len(items) > MAX_TASKS:
        lines.append(texts.TUGAS_MORE.format(count=len(items) - MAX_TASKS))
    return "\n".join(lines)


# ------------------------------------------------------------------ materi

async def _materi(ctx: ToolContext, args: dict) -> str:
    sync, msg = _gate(ctx)
    if msg:
        return msg
    query = _arg_text(args, "query")
    rows = sync.store.list_materials()
    matched = search_materials(rows, query) if query else list(rows)
    text = views.format_materi(matched[:MAX_MATERI], query)
    if len(matched) > MAX_MATERI:
        text += "\n" + texts.MATERI_MORE.format(count=len(matched) - MAX_MATERI)
    return text


# ------------------------------------------------------------------ status

def _fmt_ts(ts: int) -> str:
    return _stamp(ts)


async def _status(ctx: ToolContext, args: dict) -> str:
    sync = _sync(ctx)
    if sync is None:
        return DISABLED
    store = sync.store
    now_ts = _now_ts(ctx)
    lines = [ui_copy.LMS_HUB_TITLE]
    last = store.get_state("last_sync_ts")
    if last and last.isdigit():
        raw = store.get_state("last_status") or "-"
        status = ui_copy.LMS_STATUS_FRIENDLY.get(raw, raw)
        lines.append(ui_copy.LMS_HUB_SYNC_LINE.format(when=_fmt_ts(int(last)), status=status))
    else:
        lines.append(ui_copy.LMS_HUB_SYNC_NEVER)
    if _has_data(sync) or store.list_courses():
        lines.append(
            ui_copy.LMS_HUB_COUNTS.format(
                tasks=len(views.pending_assignments(store, now_ts)),
                courses=len(store.list_courses()),
                materials=len(store.list_materials()),
            )
        )
    else:
        lines.append(NO_DATA)
    if store.get_state("last_status") == "token_error" or store.get_state("paused_token_fp"):
        lines.append(texts.LMS_STATUS_PAUSED)
    raw_snooze = store.get_state(SNOOZE_KEY)
    if raw_snooze and raw_snooze.isdigit() and int(raw_snooze) > now_ts:
        lines.append(f"Notifikasi dijeda sampai {_fmt_ts(int(raw_snooze))}")
    else:
        lines.append(ui_copy.LMS_HUB_NOTIF_ON)
    lines.append(f"Sekarang: {_stamp(now_ts)}")
    return "\n".join(lines)


# ------------------------------------------------------------------- build

_NOTE = {
    "type": "string",
    "description": "Opsional. Tidak dipakai, boleh dikosongkan.",
    "maxLength": 200,
}


def build_lms_tools() -> list[Tool]:
    return [
        Tool(
            name="lms_jadwal",
            description=(
                "Jadwal kuliah beserta ruang dan dosen dari data LMS lokal (tanpa sync). Tanggal memakai zona waktu bot. "
                "Pilih hari ini, besok, minggu (satu pekan), atau nama hari."
            ),
            schema={
                "type": "object",
                "properties": {
                    "day": {
                        "type": "string",
                        "description": (
                            "Hari yang dicari: 'hari ini', 'besok', 'minggu', atau nama "
                            "hari seperti 'senin'. Default 'hari ini'."
                        ),
                        "maxLength": 40,
                    }
                },
            },
            risk=Risk.READ,
            handler=_jadwal,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
        ),
        Tool(
            name="lms_tugas",
            description=(
                "Daftar tugas kuliah yang belum lewat deadline, lengkap dengan deadline "
                "absolut (zona waktu bot) dan sisa waktu. Data dari LMS lokal."
            ),
            schema={
                "type": "object",
                "properties": {
                    "within_days": {
                        "type": "integer",
                        "description": "Opsional. Hanya tugas dengan deadline dalam N hari ke depan.",
                        "minimum": 1,
                        "maximum": 365,
                    }
                },
            },
            risk=Risk.READ,
            handler=_tugas,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
        ),
        Tool(
            name="lms_materi",
            description=(
                "Cari materi kuliah yang sudah tercatat dari LMS lokal berdasarkan kata "
                f"kunci (nama materi, file, atau matkul). Maksimal {MAX_MATERI} hasil."
            ),
            schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Kata kunci pencarian materi. Kosong berarti materi terbaru.",
                        "maxLength": 200,
                    }
                },
                "required": ["query"],
            },
            risk=Risk.READ,
            handler=_materi,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
        ),
        Tool(
            name="lms_status",
            description=(
                "Status LMS: waktu sync terakhir, jumlah tugas, matkul dan materi, serta "
                "apakah notifikasi sedang dijeda. Tidak memulai sync."
            ),
            schema={"type": "object", "properties": {"note": _NOTE}},
            risk=Risk.READ,
            handler=_status,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
        ),
    ]
