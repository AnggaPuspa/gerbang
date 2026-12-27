"""Pure text builders for /jadwal, /tugas, /materi, the /routine digest and /ask context."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Sequence

from app import texts
from app.i18n import t
from app.lms.format import LOCAL_TZ, day_label, format_date, format_deadline, to_local
from app.lms.models import Assignment, ScheduleEntry
from app.lms.parse import normalize
from app.lms.schedule_source import day_index
from app.lms.store import LmsStore
from app.tz import tz_label

MAX_TASK_LINES = 15
MAX_MATERI_LINES = 12
_LMS_INTENT_RE = re.compile(
    r"\b(tugas|deadline|dead line|jadwal|kuliah|matkul|mata kuliah|kelas|dosen|ruang|"
    r"lms|ngumpul|kumpul|dikumpulkan|submit|assignment|quiz|ujian|uts|uas|praktikum)\b",
    re.IGNORECASE,
)


def is_lms_question(text: str) -> bool:
    return bool(_LMS_INTENT_RE.search(text or ""))


def parse_jadwal_arg(arg: str, local_now: datetime) -> tuple[str, int | None] | None:
    """Return ``("day", weekday)``, ``("week", None)`` or None when unknown."""
    key = normalize(arg)
    if key in ("", "hari ini", "hariini", "today"):
        return "day", local_now.weekday()
    if key in ("besok", "esok", "tomorrow"):
        return "day", (local_now + timedelta(days=1)).weekday()
    if key in ("minggu", "pekan", "seminggu", "minggu ini", "week", "this week"):
        return "week", None
    key = key.removeprefix("hari ").strip()
    idx = day_index(key)
    if idx is not None:
        return "day", idx
    return None


def _entry_line(e: ScheduleEntry) -> str:
    time = f"{e.start}-{e.end}" if e.end else e.start
    room = f" ({e.room})" if e.room else ""
    line = texts.JADWAL_ITEM.format(time=time, course=e.course_name, room=room)
    return f"{line} - {e.teacher}" if e.teacher else line


def format_day_schedule(entries: Sequence[ScheduleEntry], day: int, label: str) -> str:
    items = [e for e in entries if e.day == day]
    if not items:
        return texts.JADWAL_EMPTY_DAY.format(label=label)
    return "\n".join([texts.JADWAL_HEADER.format(label=label), *(_entry_line(e) for e in items)])


def format_week_schedule(entries: Sequence[ScheduleEntry]) -> str:
    lines = [texts.JADWAL_WEEK_HEADER]
    for day in range(7):
        items = [e for e in entries if e.day == day]
        if items:
            lines.append(texts.JADWAL_DAY_LINE.format(day=day_label(day)))
            lines.extend(_entry_line(e) for e in items)
    return "\n".join(lines)


def format_jadwal(store: LmsStore, arg: str, local_now: datetime) -> str:
    """Reply for ``/jadwal``."""
    parsed = parse_jadwal_arg(arg, local_now)
    if parsed is None:
        return texts.JADWAL_USAGE
    entries = store.list_schedule()
    if not entries:
        return texts.JADWAL_EMPTY_ALL
    kind, day = parsed
    if kind == "week":
        return format_week_schedule(entries)
    assert day is not None
    return format_day_schedule(entries, day, _day_label_for(day, local_now))


def _day_label_for(day: int, local_now: datetime) -> str:
    if day == local_now.weekday():
        return texts.JADWAL_LABEL_TODAY.format(day=day_label(day))
    if day == (local_now + timedelta(days=1)).weekday():
        return texts.JADWAL_LABEL_TOMORROW.format(day=day_label(day))
    return day_label(day)


def time_left(deadline_ts: int, now_ts: int) -> str:
    hours = (deadline_ts - now_ts) // 3600
    if hours < 1:
        return texts.TUGAS_LEFT_SOON
    if hours < 48:
        return texts.TUGAS_LEFT_HOURS.format(hours=hours)
    return texts.TUGAS_LEFT_DAYS.format(days=hours // 24)


def pending_assignments(store: LmsStore, now_ts: int) -> list[Assignment]:
    return [a for a in store.list_assignments() if a.deadline_ts > now_ts]


def format_tugas(store: LmsStore, now_ts: int) -> str:
    items = pending_assignments(store, now_ts)
    if not items:
        return texts.TUGAS_EMPTY
    lines = [texts.TUGAS_HEADER.format(count=len(items))]
    for a in items[:MAX_TASK_LINES]:
        lines.append(
            texts.TUGAS_ITEM.format(
                name=a.name,
                course=a.course_name or "-",
                deadline=format_deadline(a.deadline_ts),
                left=time_left(a.deadline_ts, now_ts),
            )
        )
    if len(items) > MAX_TASK_LINES:
        lines.append(texts.TUGAS_MORE.format(count=len(items) - MAX_TASK_LINES))
    return "\n".join(lines)


def format_materi(rows: Sequence, query: str) -> str:
    """Reply for ``/materi`` from already filtered ledger rows."""
    query = query.strip()
    if not rows:
        return texts.MATERI_NOT_FOUND.format(query=query) if query else texts.MATERI_EMPTY
    header = (
        texts.MATERI_HEADER_SEARCH.format(query=query, count=len(rows))
        if query
        else texts.MATERI_HEADER_RECENT.format(count=len(rows))
    )
    lines = [header]
    for r in rows[:MAX_MATERI_LINES]:
        file = f" - {r['file_name']}" if r["file_name"] else ""
        saved = texts.MATERI_SAVED if r["download_state"] == "done" else ""
        lines.append(
            texts.MATERI_ITEM.format(
                name=r["module_name"], course=r["course_name"], file=file, saved=saved
            )
        )
    if len(rows) > MAX_MATERI_LINES:
        lines.append(texts.MATERI_MORE.format(count=len(rows) - MAX_MATERI_LINES))
    return "\n".join(lines)


def build_digest(store: LmsStore, now: datetime) -> str:
    """Daily digest for the ``lms`` routine: today's schedule plus pending tasks."""
    local = now.astimezone(LOCAL_TZ)
    now_ts = int(now.timestamp())
    lines = [texts.LMS_DIGEST_HEADER.format(date=format_date(local)), "", texts.LMS_DIGEST_SCHEDULE]
    today = store.list_schedule(local.weekday())
    if today:
        lines.extend(_entry_line(e) for e in today)
    else:
        lines.append(texts.LMS_DIGEST_NO_SCHEDULE)
    lines.extend(["", texts.LMS_DIGEST_TASKS])
    tasks = pending_assignments(store, now_ts)
    if not tasks:
        lines.append(texts.LMS_DIGEST_NO_TASKS)
    for a in tasks[:MAX_TASK_LINES]:
        lines.append(
            texts.TUGAS_ITEM.format(
                name=a.name,
                course=a.course_name or "-",
                deadline=format_deadline(a.deadline_ts),
                left=time_left(a.deadline_ts, now_ts),
            )
        )
    if len(tasks) > MAX_TASK_LINES:
        lines.append(texts.TUGAS_MORE.format(count=len(tasks) - MAX_TASK_LINES))
    return "\n".join(lines)


def build_ask_context(store: LmsStore, now: datetime) -> str:
    """Deterministic block for /ask: weekly schedule plus pending tasks, absolute dates."""
    now_ts = int(now.timestamp())
    local = to_local(now_ts)
    lines = [texts.LMS_ASK_BLOCK_HEADER, f"{t('prompts.NOW_LABEL')}: {format_date(local)} {local:%H:%M} {tz_label(local)}"]
    lines.append(texts.LMS_ASK_SCHEDULE)
    entries = store.list_schedule()
    if not entries:
        lines.append(texts.LMS_ASK_NONE)
    lines.extend(f"- {day_label(e.day)}: {_entry_line(e)[2:]}" for e in entries)
    lines.append(texts.LMS_ASK_TASKS)
    tasks = pending_assignments(store, now_ts)
    if not tasks:
        lines.append(texts.LMS_ASK_NONE)
    lines.extend(
        f"- {a.name} ({a.course_name or '-'}), deadline {format_deadline(a.deadline_ts)}"
        for a in tasks[:30]
    )
    return "\n".join(lines)
