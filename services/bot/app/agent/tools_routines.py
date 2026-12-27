"""Routine tools for the personal agent (Requirement 8).

Repo, engine, runner and clock come from `ctx.bot_data` keys `routine_repo`,
`routine_engine`, `routine_runner` and `clock`. All results are plain text.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app.agent import copy as texts
from app.agent.tools import Risk, Tool, ToolContext
from app.routines.model import (
    NAME_MAX_LEN,
    PURPOSE_MAX_LEN,
    BankScope,
    Routine,
    ScheduleSpec,
    validate_routine,
)
from app.routines.repo import RoutineLimitError, RoutineValidationError
from app.routines.schedule import (
    format_relative,
    format_schedule,
    next_occurrence,
    resolve_local,
)
from app.tz import ZONE_NAME

log = logging.getLogger(__name__)

DEFAULT_TZ = ZONE_NAME
LIST_LIMIT = 20
_TIME_RE = re.compile(r"^(\d{1,2})[:.](\d{2})$")
_STATUS_EMOJI = {"active": "🟢", "paused": "⏸", "done": "✅"}

_SCHEDULE_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["once", "daily", "weekly"]},
        "time": {"type": "string", "description": "Jam lokal, format HH:MM"},
        "date": {"type": "string", "description": "YYYY-MM-DD, wajib untuk once"},
        "weekdays": {
            "type": "array",
            "items": {"type": "integer", "minimum": 1, "maximum": 7},
            "description": "Hari untuk weekly, Senin = 1 sampai Minggu = 7",
        },
        "timezone": {"type": "string", "description": "Zona IANA, default zona waktu bot"},
    },
    "required": ["type", "time"],
}


class _ScheduleError(Exception):
    pass


def _now(ctx: ToolContext) -> datetime:
    clock = ctx.bot_data.get("clock")
    if clock is not None:
        return clock.now()
    return ctx.now


def _deps(ctx: ToolContext):
    return (
        ctx.bot_data.get("routine_repo"),
        ctx.bot_data.get("routine_engine"),
        ctx.bot_data.get("routine_runner"),
    )


def _parse_id(args: dict) -> int | None:
    value = args.get("id")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _parse_schedule(raw: dict, now: datetime) -> ScheduleSpec:
    """Build a ScheduleSpec from the tool schedule shape (weekdays 1..7 -> 0..6)."""
    kind = raw.get("type")
    match = _TIME_RE.match(str(raw.get("time", "")).strip())
    if match is None or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise _ScheduleError("Error: schedule.time harus berformat HH:MM, contoh 08:30")
    wall = time(int(match.group(1)), int(match.group(2)))
    tz = raw.get("timezone") or DEFAULT_TZ
    try:
        ZoneInfo(tz)
    except Exception:  # noqa: BLE001 - unknown or malformed zone name
        raise _ScheduleError(f"Error: {texts.ROUTINE_RULE_EXPLANATIONS['timezone']}") from None
    day: date | None = None
    if raw.get("date") is not None:
        try:
            day = date.fromisoformat(str(raw["date"]).strip())
        except ValueError:
            raise _ScheduleError("Error: schedule.date harus berformat YYYY-MM-DD") from None
    days = raw.get("weekdays")
    weekdays: frozenset[int] = frozenset()
    if days is not None:
        if not isinstance(days, list) or any(
            isinstance(d, bool) or not isinstance(d, int) or not 1 <= d <= 7 for d in days
        ):
            raise _ScheduleError(f"Error: {texts.ROUTINE_RULE_EXPLANATIONS['weekdays']}")
        weekdays = frozenset(d - 1 for d in days)
    spec = ScheduleSpec(kind=kind, tz=tz, time=wall, date=day, weekdays=weekdays)
    if kind == "once" and day is not None:
        if resolve_local(day, wall, tz) <= now:
            raise _ScheduleError(texts.ROUTINE_TOOL_PAST)
    return spec


def _problems_text(problems: list[str]) -> str:
    parts = [
        f"{code}: {texts.ROUTINE_RULE_EXPLANATIONS.get(code, 'tidak valid')}"
        for code in problems
    ]
    return "Error: " + "; ".join(parts)


def _summary_line(r: Routine, now: datetime) -> str:
    emoji = _STATUS_EMOJI.get(r.status, "")
    nxt = (
        format_relative(r.next_run_at, now, r.schedule.tz)
        if r.next_run_at is not None
        else "-"
    )
    return (
        f"#{r.id} {emoji} {r.name} | {r.kind} | "
        f"{format_schedule(r.schedule, now)} | berikutnya: {nxt}"
    )


def _next_text(r: Routine, now: datetime) -> str:
    if r.next_run_at is None:
        return "-"
    return format_relative(r.next_run_at, now, r.schedule.tz)


def build_routine_tools(bot_data: dict | None = None) -> list[Tool]:
    # describe(args) gets no ToolContext, so remember the last bot_data seen by a handler.
    seen: dict = {"bot_data": bot_data} if bot_data is not None else {}

    def remember(ctx: ToolContext) -> None:
        seen["bot_data"] = ctx.bot_data

    async def routine_list(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, _, _ = _deps(ctx)
        if repo is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        now = _now(ctx)
        items = repo.list_routines()
        if not items:
            return texts.ROUTINE_TOOL_EMPTY
        return "\n".join(_summary_line(r, now) for r in items[:LIST_LIMIT])

    async def routine_create(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, _, _ = _deps(ctx)
        if repo is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        now = _now(ctx)
        name = " ".join(str(args.get("name", "")).split())
        kind = args.get("kind")
        prompt = str(args.get("prompt", "")).strip()
        try:
            spec = _parse_schedule(args["schedule"], now)
        except _ScheduleError as exc:
            return str(exc)
        scope = BankScope("none")
        problems = validate_routine(name, kind, spec, prompt, scope)
        if problems:
            return _problems_text(problems)
        try:
            routine = repo.create_routine(name, kind, spec, prompt, scope, now)
        except RoutineLimitError:
            return texts.ROUTINE_TOOL_LIMIT
        except RoutineValidationError as exc:
            if "date" in exc.problems and spec.kind == "once":
                return texts.ROUTINE_TOOL_PAST
            return _problems_text(exc.problems)
        return (
            f'Rutinitas #{routine.id} "{routine.name}" dibuat. '
            f"Jadwal: {format_schedule(routine.schedule, now)}. "
            f"Berikutnya: {_next_text(routine, now)}."
        )

    async def routine_update(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, _, _ = _deps(ctx)
        if repo is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        rid = _parse_id(args)
        routine = repo.get_routine(rid) if rid is not None else None
        if routine is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        now = _now(ctx)
        changes: dict = {}
        if args.get("name") is not None:
            changes["name"] = " ".join(str(args["name"]).split())
        if args.get("prompt") is not None:
            changes["purpose"] = str(args["prompt"]).strip()
        if args.get("schedule") is not None:
            try:
                spec = _parse_schedule(args["schedule"], now)
            except _ScheduleError as exc:
                return str(exc)
            nxt = next_occurrence(spec, now)
            if nxt is None and spec.kind == "once":
                return texts.ROUTINE_TOOL_PAST
            changes["schedule"] = spec
            if routine.status in ("active", "done"):
                changes["status"] = "active"
                changes["next_run_at"] = nxt
            else:  # paused stays paused without a next run
                changes["next_run_at"] = None
        if not changes:
            return texts.ROUTINE_TOOL_NOTHING_TO_UPDATE
        problems = validate_routine(
            changes.get("name", routine.name),
            routine.kind,
            changes.get("schedule", routine.schedule),
            changes.get("purpose", routine.purpose),
            routine.scope,
        )
        if problems:
            return _problems_text(problems)
        try:
            updated = repo.update_routine(routine.id, now, **changes)
        except RoutineValidationError as exc:
            return _problems_text(exc.problems)
        if updated is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        return (
            f'Rutinitas #{updated.id} "{updated.name}" diubah. '
            f"Jadwal: {format_schedule(updated.schedule, now)}. "
            f"Berikutnya: {_next_text(updated, now)}."
        )

    async def routine_pause(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, engine, _ = _deps(ctx)
        if repo is None or engine is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        rid = _parse_id(args)
        if rid is None or repo.get_routine(rid) is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        updated = engine.pause(rid, _now(ctx))
        if updated is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        if updated.status == "done":
            return texts.ROUTINE_TOOL_DONE.format(id=updated.id)
        return f'Rutinitas #{updated.id} "{updated.name}" dijeda.'

    async def routine_resume(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, engine, _ = _deps(ctx)
        if repo is None or engine is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        rid = _parse_id(args)
        if rid is None or repo.get_routine(rid) is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        now = _now(ctx)
        updated = engine.resume(rid, now)
        if updated is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        if updated.status == "paused":
            return texts.ROUTINE_TOOL_RESUME_PAST.format(id=updated.id)
        if updated.status == "done":
            return texts.ROUTINE_TOOL_DONE.format(id=updated.id)
        return (
            f'Rutinitas #{updated.id} "{updated.name}" dilanjutkan. '
            f"Berikutnya: {_next_text(updated, now)}."
        )

    async def routine_run_now(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, _, runner = _deps(ctx)
        if repo is None or runner is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        rid = _parse_id(args)
        routine = repo.get_routine(rid) if rid is not None else None
        if routine is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        if not runner.request_manual(routine):
            return texts.ROUTINE_TOOL_BUSY
        return texts.ROUTINE_TOOL_RUN_STARTED

    async def routine_delete(ctx: ToolContext, args: dict) -> str:
        remember(ctx)
        repo, _, _ = _deps(ctx)
        if repo is None:
            return texts.ROUTINE_TOOL_UNAVAILABLE
        rid = _parse_id(args)
        if rid is None:
            return texts.ROUTINE_TOOL_NOT_FOUND
        routine = repo.get_routine(rid)
        if routine is None or not repo.delete_routine(rid):
            return texts.ROUTINE_TOOL_NOT_FOUND
        return f'Rutinitas #{rid} "{routine.name}" dihapus.'

    def describe_delete(args: dict) -> str:
        rid = args.get("id")
        base = f"Hapus rutinitas #{rid}"
        try:
            repo = (seen.get("bot_data") or {}).get("routine_repo")
            if repo is None or isinstance(rid, bool) or not isinstance(rid, int):
                return base
            routine = repo.get_routine(rid)
            return f"{base} {routine.name}" if routine is not None else base
        except Exception as exc:  # noqa: BLE001 - a summary must never fail
            log.warning("routine describe failed: %s", type(exc).__name__)
            return base

    id_schema = {
        "type": "object",
        "properties": {"id": {"type": "integer", "minimum": 1, "description": "ID rutinitas"}},
        "required": ["id"],
    }
    group = "routine"
    status = texts.STATUS_ROUTINE
    return [
        Tool(
            name="routine_list",
            description="Daftar rutinitas (id, status, nama, jenis, jadwal, jadwal berikutnya).",
            schema={"type": "object", "properties": {"note": {"type": "string"}}},
            risk=Risk.READ,
            handler=routine_list,
            status=status,
            group=group,
        ),
        Tool(
            name="routine_create",
            description=(
                "Buat rutinitas. kind 'reminder' untuk teks pengingat tetap tanpa model, "
                "'agent' untuk tugas yang butuh alat atau penalaran. Maksimal 20 rutinitas. "
                "Buat/ubah/jeda/lanjut/jalankan/hapus langsung dari bahasa biasa tanpa menanyakan "
                "field yang bisa disimpulkan (nama dari permintaan, zona waktu bot)."
            ),
            schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": f"Maks {NAME_MAX_LEN} karakter"},
                    "kind": {"type": "string", "enum": ["agent", "reminder"]},
                    "schedule": _SCHEDULE_SCHEMA,
                    "prompt": {
                        "type": "string",
                        "description": f"Teks pengingat atau instruksi, maks {PURPOSE_MAX_LEN} karakter",
                    },
                },
                "required": ["name", "kind", "schedule", "prompt"],
            },
            risk=Risk.WRITE,
            handler=routine_create,
            status=status,
            group=group,
        ),
        Tool(
            name="routine_update",
            description="Ubah nama, jadwal, atau prompt satu rutinitas berdasarkan id.",
            schema={
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "minimum": 1},
                    "name": {"type": "string"},
                    "schedule": _SCHEDULE_SCHEMA,
                    "prompt": {"type": "string"},
                },
                "required": ["id"],
            },
            risk=Risk.WRITE,
            handler=routine_update,
            status=status,
            group=group,
        ),
        Tool(
            name="routine_pause",
            description="Jeda rutinitas berdasarkan id.",
            schema=id_schema,
            risk=Risk.WRITE,
            handler=routine_pause,
            status=status,
            group=group,
        ),
        Tool(
            name="routine_resume",
            description="Lanjutkan rutinitas yang dijeda berdasarkan id.",
            schema=id_schema,
            risk=Risk.WRITE,
            handler=routine_resume,
            status=status,
            group=group,
        ),
        Tool(
            name="routine_run_now",
            description="Jalankan rutinitas sekarang tanpa mengubah jadwalnya.",
            schema=id_schema,
            risk=Risk.WRITE,
            handler=routine_run_now,
            status=status,
            group=group,
        ),
        Tool(
            name="routine_delete",
            description="Hapus rutinitas berdasarkan id. Perlu konfirmasi pengguna.",
            schema=id_schema,
            risk=Risk.DESTRUCTIVE,
            handler=routine_delete,
            status=status,
            describe=describe_delete,
            group=group,
        ),
    ]
