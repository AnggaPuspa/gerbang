"""Read-only LMS tools: lecturer announcements, quizzes and grades per course."""

from __future__ import annotations

import logging
from typing import Any

from app.agent import copy as agent_copy
from app.agent.tools import Risk, Tool, ToolContext
from app.lms.client import LmsError, LmsTokenError
from app.lms.format import format_date, to_local
from app.lms.parse import normalize, parse_site_info, strip_html
from app.tz import tz_label

log = logging.getLogger(__name__)

GROUP = "lms"
MAX_COURSES = 8
MAX_ITEMS = 8
EXCERPT = 220
DISABLED = "LMS belum diaktifkan."
NO_CLIENT = "LMS tidak bisa dihubungi sekarang (token belum diset)."
NO_COURSES = "Belum ada mata kuliah tersimpan, sync LMS dulu."
TOKEN_FAILED = "Token LMS ditolak, tidak bisa membaca data."
FAILED = "Gagal membaca data dari LMS."


def _stamp(ts: int) -> str:
    if not ts:
        return "-"
    local = to_local(int(ts))
    return f"{format_date(local)} {local:%H:%M} {tz_label(local)}"


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _courses(ctx: ToolContext, course: str) -> tuple[Any, list, str | None]:
    sync = ctx.bot_data.get("lms_sync") if ctx.bot_data is not None else None
    if sync is None:
        return None, [], DISABLED
    if sync.client is None:
        return None, [], NO_CLIENT
    courses = sync.store.list_courses()
    if not courses:
        return None, [], NO_COURSES
    words = normalize(course).split()
    if words:
        courses = [c for c in courses if all(w in normalize(c.fullname + " " + c.shortname) for w in words)]
        if not courses:
            known = ', '.join(c.fullname for c in sync.store.list_courses()[:8])
            return None, [], f"Matkul '{course}' tidak ditemukan. Matkul yang ada: {known}."
    return sync, courses[:MAX_COURSES], None


async def _user_id(sync: Any) -> int:
    cached = sync.store.get_state("user_id")
    if cached and cached.isdigit():
        return int(cached)
    info = parse_site_info(await sync.client.site_info())
    if info.user_id > 0:
        sync.store.set_state("user_id", str(info.user_id))
    return info.user_id


def _arg(args: dict, key: str) -> str:
    v = args.get(key)
    return v.strip() if isinstance(v, str) else ""


async def _pengumuman(ctx: ToolContext, args: dict) -> str:
    sync, courses, err = _courses(ctx, _arg(args, "course"))
    if err:
        return err
    names = {c.id: c.fullname for c in courses}
    rows: list[tuple[int, str]] = []
    try:
        forums = await sync.client.forums(list(names))
        news = [f for f in forums if str(f.get("type")) == "news"] or forums
        for forum in news[:MAX_COURSES]:
            for d in await sync.client.forum_discussions(_int(forum.get("id")), perpage=3):
                ts = _int(d.get("timemodified") or d.get("created"))
                subject = strip_html(str(d.get("subject") or d.get("name") or "")).strip()
                body = " ".join(strip_html(str(d.get("message") or "")).split())[:EXCERPT]
                who = str(d.get("userfullname") or "").strip()
                course = names.get(_int(forum.get("course")), "")
                line = f"- {_stamp(ts)} | {course} | {subject}"
                if who:
                    line += f" (oleh {who})"
                if body:
                    line += f": {body}"
                rows.append((ts, line))
    except LmsTokenError:
        return TOKEN_FAILED
    except LmsError:
        return FAILED
    if not rows:
        return "Tidak ada pengumuman atau diskusi terbaru."
    rows.sort(key=lambda r: r[0], reverse=True)
    return "Pengumuman terbaru:\n" + "\n".join(line for _, line in rows[:MAX_ITEMS])


async def _quiz(ctx: ToolContext, args: dict) -> str:
    sync, courses, err = _courses(ctx, _arg(args, "course"))
    if err:
        return err
    names = {c.id: c.fullname for c in courses}
    now = int(ctx.now.timestamp())
    try:
        quizzes = await sync.client.quizzes(list(names))
    except LmsTokenError:
        return TOKEN_FAILED
    except LmsError:
        return FAILED
    rows: list[tuple[int, str]] = []
    for q in quizzes:
        opens, closes = _int(q.get("timeopen")), _int(q.get("timeclose"))
        if closes and closes < now:
            continue
        if opens and opens > now:
            state = "belum dibuka"
        else:
            state = "sedang dibuka"
        limit = _int(q.get("timelimit"))
        extra = f", batas waktu {limit // 60} menit" if limit else ""
        course = names.get(_int(q.get("course")), "")
        line = (
            f"- {q.get('name')} | {course} | buka {_stamp(opens)} | tutup {_stamp(closes)} "
            f"| {state}{extra}"
        )
        rows.append((closes or opens or 2**31, line))
    if not rows:
        return "Tidak ada quiz yang akan datang atau sedang dibuka. (Status pengerjaan tidak dibaca.)"
    rows.sort(key=lambda r: r[0])
    return "Quiz aktif/mendatang:\n" + "\n".join(line for _, line in rows[:MAX_ITEMS])


async def _nilai(ctx: ToolContext, args: dict) -> str:
    sync, courses, err = _courses(ctx, _arg(args, "course"))
    if err:
        return err
    try:
        user_id = await _user_id(sync)
        if user_id <= 0:
            return FAILED
        blocks: list[str] = []
        for c in courses:
            lines = []
            for item in await sync.client.grade_items(c.id, user_id):
                grade = strip_html(str(item.get("gradeformatted") or "")).strip()
                if not grade or grade in ("-", "Tidak ada"):
                    continue
                name = strip_html(str(item.get("itemname") or "")).strip() or "Total mata kuliah"
                pct = strip_html(str(item.get("percentageformatted") or "")).strip()
                lines.append(f"  - {name}: {grade}" + (f" ({pct})" if pct and pct != "-" else ""))
            if lines:
                blocks.append(f"{c.fullname}:\n" + "\n".join(lines[:MAX_ITEMS * 2]))
    except LmsTokenError:
        return TOKEN_FAILED
    except LmsError:
        return FAILED
    if not blocks:
        return "Belum ada nilai yang keluar."
    return "Nilai:\n" + "\n".join(blocks)


_COURSE_PROP = {
    "course": {
        "type": "string",
        "description": "Opsional. Nama matkul untuk memfilter. Kosong berarti semua matkul.",
        "maxLength": 100,
    }
}


def build_lms_academic_tools(*, grades: bool = False) -> list[Tool]:
    """Announcements and quizzes; the grades tool only when ``grades`` is true."""
    def tool(name: str, description: str, handler: Any) -> Tool:
        return Tool(
            name=name,
            description=description,
            schema={"type": "object", "properties": dict(_COURSE_PROP)},
            risk=Risk.READ,
            handler=handler,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
            timeout=60.0,
        )

    tools = [
        tool(
            "lms_pengumuman",
            "Pengumuman dosen: pengumuman dan diskusi terbaru di forum LMS (live dari LMS), "
            "per matkul atau semua.",
            _pengumuman,
        ),
        tool(
            "lms_quiz",
            "Quiz LMS yang sedang dibuka atau akan datang: judul, matkul, waktu buka dan tutup (zona waktu bot).",
            _quiz,
        ),
    ]
    if grades:
        tools.append(
            tool(
                "lms_nilai",
                "Nilai yang sudah keluar per matkul dari LMS (item nilai dan persentase).",
                _nilai,
            )
        )
    return tools
