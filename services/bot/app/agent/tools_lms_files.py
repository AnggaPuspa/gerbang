"""On-demand LMS material tools: list new materials and fetch one on request.

``lms_materi_ambil`` downloads a file from Moodle (streamed, never fully in memory)
and saves it to the Drive ``_materi`` folder and/or sends it to the Telegram chat.
Ambiguous requests return a numbered list and download nothing.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from typing import Any

from app.agent import copy as agent_copy
from app.agent import preview as pv
from app.agent.hints import did_you_mean
from app.agent.tools import Risk, Tool, ToolContext
from app.config import COURSES_BANK
from app.drive.reader import DriveError
from app.drive.send import send_document
from app.lms.client import LmsDownloadRefused, LmsError, LmsTokenError, same_origin
from app.lms.format import format_date, to_local
from app.lms.materials import atomic_writer, course_dir, search_materials, slugify
from app.security import UnsafePathError

log = logging.getLogger(__name__)

GROUP = "lms"
CHOICE_KEY = "agent_choice"
CHOICE_TTL = 15 * 60
MAX_LIST = 10
ALLOWED_EXT = frozenset(
    ".pdf .doc .docx .ppt .pptx .xls .xlsx .txt .md .csv .zip .rar .7z "
    ".png .jpg .jpeg .gif .webp".split()
)
TMP_LIMIT = 12 * 1024 * 1024  # /tmp tmpfs is 16 MB in the container
_MB = 1024 * 1024

DISABLED = "LMS belum diaktifkan."
NO_CLIENT = "LMS tidak bisa dihubungi sekarang (token belum diset)."
NO_MATCH = "Tidak ada materi yang cocok."
BAD_CHOICE = "Pilihan tidak valid atau sudah kedaluwarsa. Sebutkan nama materinya lagi."
NO_TARGET = "Sebutkan materi yang dicari (query) atau nomor pilihan (choice)."
NOT_ALLOWED = "Tipe file {ext} tidak diizinkan untuk diunduh."
NO_FILE = "Materi ini tidak punya file untuk diunduh."
TOO_BIG = "File {name} ({size}) melebihi batas unduh {limit}."
NEED_DRIVE = (
    "File {name} ({size}) terlalu besar untuk dikirim langsung dan folder materi di Drive "
    "belum aktif. Aktifkan mount _materi dulu."
)
DRIVE_OFF = "Folder materi di Drive belum aktif, jadi tidak bisa disimpan ke Drive."
ROUTINE_CAP = "Batas unduhan per rutinitas ({n}) tercapai. Tidak mengunduh lagi."
FAILED = "Gagal mengunduh materi dari LMS. Tidak ada yang tersimpan."
TOKEN_FAILED = "Token LMS ditolak. Tidak bisa mengunduh sekarang."

PREVIEW_ROUTINE = "Pratinjau tidak tersedia di rutinitas. Pakai destination drive atau telegram."
PREVIEW_OFF = (
    "Fitur pratinjau tidak aktif atau server Drive belum mendukungnya. Tawarkan "
    "destination telegram (kirim file) atau drive (simpan saja)."
)
PREVIEW_UNSUPPORTED = (
    "Format {ext} belum bisa dipratinjau di Telegram. Tawarkan destination telegram "
    "(kirim file) atau drive (simpan ke Drive)."
)
PREVIEW_NEEDS_DRIVE = (
    "Folder materi di Drive belum aktif, jadi materi tidak bisa dipratinjau. "
    "Tawarkan destination telegram untuk mengirim file-nya."
)
PREVIEW_READY = "Tombol {label} untuk {name} sudah disiapkan (berlaku {expires}). Jangan tulis URL."
PREVIEW_FAILED = "Pratinjau belum bisa disiapkan ({reason}) Tawarkan destination telegram."
_MATERI_PREFIX = f"{COURSES_BANK}/_materi/"

_SAFE_NAME = re.compile(r"[^\w .()\-]")


def _human(size: int) -> str:
    if size >= _MB:
        return f"{size / _MB:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def _sync(ctx: ToolContext) -> Any:
    return ctx.bot_data.get("lms_sync") if ctx.bot_data is not None else None


def _arg(args: dict, key: str) -> str:
    v = args.get(key)
    return v.strip() if isinstance(v, str) else ""


def clean_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/"))
    base = _SAFE_NAME.sub("", base).strip(" .")
    stem, ext = os.path.splitext(base)
    stem = stem.strip(" .")[:100] or "materi"
    return stem + ext.lower()


def _row_line(i: int, r: Any) -> str:
    when = format_date(to_local(int(r["first_seen_ts"])))
    size = _human(int(r["file_size"])) if r["file_size"] else "?"
    return f"{i}. {r['course_name']} · {r['module_name']} ({r['file_name']}, {size}, {when})"


def _downloadable(rows: list) -> list:
    return [r for r in rows if r["file_url"]]


# --------------------------------------------------------------- lms_materi_baru

async def _baru(ctx: ToolContext, args: dict) -> str:
    sync = _sync(ctx)
    if sync is None:
        return DISABLED
    days = args.get("days") if isinstance(args.get("days"), int) else 7
    course = _arg(args, "course")
    since = int(ctx.now.timestamp()) - days * 86400
    rows = [r for r in sync.store.list_materials() if not r["baseline"] and r["first_seen_ts"] >= since]
    rows = _downloadable(rows)
    if course:
        rows = search_materials(rows, course)
    if not rows:
        return f"Tidak ada materi baru dalam {days} hari terakhir."
    lines = [_row_line(i, r) for i, r in enumerate(rows[:MAX_LIST], 1)]
    extra = len(rows) - MAX_LIST
    out = f"Materi baru ({len(rows)}):\n" + "\n".join(lines)
    if extra > 0:
        out += f"\n… dan {extra} lainnya."
    return out


# -------------------------------------------------------------- lms_materi_ambil

def _store_choice(sync: Any, ctx: ToolContext, rows: list) -> None:
    payload = {"ts": int(ctx.now.timestamp()), "keys": [r["key"] for r in rows[:MAX_LIST]]}
    sync.store.set_state(CHOICE_KEY, json.dumps(payload))


def _load_choice(sync: Any, ctx: ToolContext) -> list[str]:
    raw = sync.store.get_state(CHOICE_KEY)
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if int(ctx.now.timestamp()) - int(data["ts"]) > CHOICE_TTL:
            return []
        return [k for k in data["keys"] if isinstance(k, str)]
    except (ValueError, KeyError, TypeError):
        return []


def _pick(sync: Any, ctx: ToolContext, query: str, choice: int | None) -> tuple[Any, str | None]:
    """Return (row, None) or (None, text to show)."""
    rows = _downloadable(list(sync.store.list_materials()))
    if choice is not None:
        keys = _load_choice(sync, ctx)
        if not (1 <= choice <= len(keys)):
            return None, BAD_CHOICE
        for r in rows:
            if r["key"] == keys[choice - 1]:
                return r, None
        return None, BAD_CHOICE
    if not query:
        return None, NO_TARGET
    matched = search_materials(rows, query)
    if not matched:
        names = [r['module_name'] for r in rows] + [r['course_name'] for r in rows]
        return None, NO_MATCH + did_you_mean(query, names)
    if len(matched) > 1:
        _store_choice(sync, ctx, matched)
        lines = [_row_line(i, r) for i, r in enumerate(matched[:MAX_LIST], 1)]
        extra = len(matched) - MAX_LIST
        text = (
            f"Ada {len(matched)} materi yang cocok, belum ada yang diunduh. "
            "Minta pengguna memilih nomor:\n" + "\n".join(lines)
        )
        if extra > 0:
            text += f"\n… dan {extra} lainnya, perjelas kata kunci."
        return None, text
    return matched[0], None


def _unique_rel(root: str, rel: str) -> str:
    stem, ext = os.path.splitext(rel)
    cand, n = rel, 2
    while os.path.exists(os.path.join(root, cand)):
        cand = f"{stem}-{n}{ext}"
        n += 1
        if n > 99:
            raise UnsafePathError("too many copies")
    return cand


async def _ambil(ctx: ToolContext, args: dict) -> str:
    sync = _sync(ctx)
    if sync is None:
        return DISABLED
    client = sync.client
    if client is None:
        return NO_CLIENT
    cfg = sync.config
    ondemand_max = _ondemand_max(ctx)
    dest = _arg(args, "destination") or "both"
    choice = args.get("choice") if isinstance(args.get("choice"), int) else None
    row, text = _pick(sync, ctx, _arg(args, "query"), choice)
    if row is None:
        return text or NO_MATCH

    if ctx.mode == "routine":
        cap = _routine_cap(ctx)
        used = getattr(ctx, "downloads", 0)
        if used >= cap:
            return ROUTINE_CAP.format(n=cap)

    name = clean_filename(row["file_name"])
    ext = os.path.splitext(name)[1]
    size = int(row["file_size"] or 0)
    if not row["file_url"]:
        return NO_FILE
    if ext not in ALLOWED_EXT:
        return NOT_ALLOWED.format(ext=ext or "(tanpa ekstensi)")
    if size > ondemand_max or not same_origin(row["file_url"], cfg.base_url):
        return TOO_BIG.format(name=name, size=_human(size), limit=_human(ondemand_max))

    materi_ok = os.path.isdir(cfg.materi_dir)
    preview = dest == "preview"
    service = _preview_service(ctx) if ctx.mode == "chat" else None
    if preview:
        if ctx.mode != "chat":
            return PREVIEW_ROUTINE
        if service is None:
            return PREVIEW_OFF
        if pv.preview_type(name) is None:
            return PREVIEW_UNSUPPORTED.format(ext=ext)
        if not materi_ok:
            return PREVIEW_NEEDS_DRIVE
    want_drive = dest in ("drive", "both", "preview")
    want_tg = dest in ("telegram", "both")
    if want_drive and not materi_ok:
        if dest == "drive":
            return DRIVE_OFF
        want_drive = False  # still send to Telegram
    if want_tg and not want_drive and size > TMP_LIMIT:
        if not materi_ok:
            return NEED_DRIVE.format(name=name, size=_human(size))
        want_drive = True  # stage on the Drive; /tmp is too small

    folder = _arg(args, "folder")
    sub = slugify(folder) if folder else course_dir(row["course_name"])
    rel = f"{sub}/{name}"
    max_bytes = ondemand_max
    saved_rel: str | None = None
    saved_abs: str | None = None
    reused = False
    try:
        if want_drive:
            existing = os.path.join(cfg.materi_dir, rel)
            if (
                preview
                and size > 0
                and os.path.isfile(existing)
                and not os.path.islink(existing)
                and os.path.getsize(existing) == size
            ):
                # Same name and same size as the LMS row: open it, no new download.
                # Anything else is saved under a unique name so content never aliases.
                reused = True
                saved_rel, saved_abs = rel, existing
            else:
                rel = _unique_rel(cfg.materi_dir, rel)
                with atomic_writer(cfg.materi_dir, rel) as (fh, final):
                    await client.download_file(row["file_url"], max_bytes, sink=fh.write)
                saved_rel, saved_abs = rel, final
        else:
            tmp = tempfile.TemporaryFile()
            try:
                await client.download_file(row["file_url"], max_bytes, sink=tmp.write)
                tmp.flush()
                tmp.seek(0)
                await _send(ctx, tmp, name, row)
            finally:
                tmp.close()
            _count(ctx)
            return f"Materi {name} dikirim ke Telegram."
    except LmsTokenError:
        return TOKEN_FAILED
    except DriveError as exc:
        return exc.message
    except (LmsError, OSError, UnsafePathError) as exc:
        log.warning("lms ondemand failed: %s", type(exc).__name__)
        return FAILED if not isinstance(exc, LmsDownloadRefused) else TOO_BIG.format(
            name=name, size=_human(size), limit=_human(max_bytes)
        )

    if reused:
        parts = [f"Materi {name} sudah ada di Drive: {_MATERI_PREFIX}{saved_rel}."]
    else:
        _count(ctx)
        parts = [f"Materi {name} disimpan di Drive: {_MATERI_PREFIX}{saved_rel}."]
    if want_tg and saved_abs:
        try:
            with open(saved_abs, "rb") as fh:
                await _send(ctx, fh, name, row)
            parts.append("Juga dikirim ke Telegram.")
        except DriveError as exc:
            parts.append(exc.message)
        except OSError:
            parts.append("File tersimpan, tapi gagal dibaca untuk dikirim.")
    if service is not None and saved_rel and pv.preview_type(name) is not None:
        parts.append(await _preview_part(ctx, service, saved_rel, name, required=preview))
    return " ".join(p for p in parts if p)


async def _preview_part(
    ctx: ToolContext, service: Any, saved_rel: str, name: str, *, required: bool
) -> str:
    """Request the preview of a saved material and attach the button. Never raises."""
    try:
        result = await service.request(_MATERI_PREFIX + saved_rel)
    except Exception as exc:  # noqa: BLE001 - preview must not fail the download
        log.warning("lms preview failed: %s", type(exc).__name__)
        return PREVIEW_FAILED.format(reason=pv.GENERIC_FAIL) if required else ""
    if not result.ok:
        return PREVIEW_FAILED.format(reason=result.reason or pv.GENERIC_FAIL) if required else ""
    button = pv.attach(ctx, result, pv.preview_type(name))
    if button is None:
        return ""
    return PREVIEW_READY.format(label=button.label, name=name, expires=pv.EXPIRES_NOTE)


def _preview_service(ctx: ToolContext) -> Any:
    service = ctx.bot_data.get("preview") if ctx.bot_data is not None else None
    return service if service is not None and getattr(service, "enabled", False) else None


async def _send(ctx: ToolContext, fh: Any, name: str, row: Any) -> None:
    caption = f"{row['course_name']} · {row['module_name']}"
    await send_document(ctx.bot, ctx.chat_id, fh, name, caption)


def _count(ctx: ToolContext) -> None:
    ctx.downloads = getattr(ctx, "downloads", 0) + 1  # type: ignore[attr-defined]


def _routine_cap(ctx: ToolContext) -> int:
    s = ctx.bot_data.get("settings") if ctx.bot_data is not None else None
    return int(getattr(s, "agent_routine_max_downloads", 3))


def _ondemand_max(ctx: ToolContext) -> int:
    s = ctx.bot_data.get("settings") if ctx.bot_data is not None else None
    return int(getattr(s, "lms_ondemand_max_mb", 45)) * _MB


def build_lms_file_tools() -> list[Tool]:
    return [
        Tool(
            name="lms_materi_baru",
            description=(
                "Daftar materi kuliah BARU dari LMS (file yang muncul setelah sync pertama). "
                "Pakai untuk 'ada materi baru?' atau sebelum mengambil materi."
            ),
            schema={
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "description": "Berapa hari ke belakang. Default 7.",
                        "minimum": 1,
                        "maximum": 90,
                    },
                    "course": {
                        "type": "string",
                        "description": "Opsional. Filter nama matkul.",
                        "maxLength": 100,
                    },
                },
            },
            risk=Risk.READ,
            handler=_baru,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
        ),
        Tool(
            name="lms_materi_ambil",
            description=(
                "Unduh SATU file materi dari LMS sekarang, lalu simpan ke Drive "
                "(courses/_materi/<matkul>/) dan/atau kirim ke Telegram. "
                "Isi query (kata kunci) ATAU choice (nomor dari daftar sebelumnya). "
                "Kalau cocok lebih dari satu, tool mengembalikan daftar bernomor dan "
                "tidak mengunduh apa pun; tampilkan daftarnya ke pengguna dan minta nomor. "
                "Default destination 'both'. Untuk 'buka/baca/lihat materi' pakai destination "
                "'preview' (materi disimpan di _materi lalu muncul tombol Buka; dokumen tidak "
                "dikirim). Tujuan unduhan: 'simpan' -> drive, 'kirim ke sini' -> telegram, keduanya "
                "-> both; tanya satu pertanyaan singkat hanya bila tidak jelas. Daftar bernomor: "
                "tampilkan apa adanya, tanya mana yang dipilih; saat pengguna menjawab angka, "
                "panggil lagi dengan choice=<angka> tanpa query. Tidak menimpa file yang sudah ada."
            ),
            schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Kata kunci materi, mis. 'modul laravel'.",
                        "maxLength": 200,
                    },
                    "choice": {
                        "type": "integer",
                        "description": "Nomor dari daftar pilihan terakhir.",
                        "minimum": 1,
                        "maximum": MAX_LIST,
                    },
                    "destination": {
                        "type": "string",
                        "enum": ["drive", "telegram", "both", "preview"],
                        "description": (
                            "Ke mana file dikirim. Default both. 'preview' = buka/baca materi "
                            "lewat tombol Web App di Telegram tanpa mengirim file."
                        ),
                    },
                    "folder": {
                        "type": "string",
                        "description": "Opsional. Nama subfolder di _materi (default nama matkul).",
                        "maxLength": 80,
                    },
                },
            },
            risk=Risk.WRITE,
            handler=_ambil,
            status="📥 Unduh materi…",
            group=GROUP,
            timeout=300.0,
        ),
    ]
