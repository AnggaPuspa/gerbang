"""Agent tools to submit an LMS assignment from Telegram, with a mandatory confirmation.

Flow: ``lms_tugas_cek`` checks the assignment rules and the current status without
changing anything, then stores a plan. ``lms_tugas_kumpul`` is DESTRUCTIVE, so the
registry shows a Batal / Ya, kirim ke LMS card (built from the stored plan, not from
model text) and only runs after the user taps yes. The plan is single use.
"""

from __future__ import annotations

import io
import json
import logging
import os
import secrets
from typing import Any

from app.agent import copy as agent_copy
from app.agent.hints import did_you_mean
from app.agent.tools import Risk, Tool, ToolContext
from app.config import COURSES_BANK
from app.drive.reader import DriveError, DriveReader
from app.lms import submit as sub
from app.lms.assign_detail import find_assignment_item
from app.lms.client import LmsApiError, LmsError, LmsTokenError
from app.lms.format import format_deadline
from app.lms.task_match import match_assignments
from app.uploads.folder_choice import SEMESTER_DIR, course_ref, match_course
from app.uploads.recent import RECENT_KEY

log = logging.getLogger(__name__)

GROUP = "lms"
PLAN_KEY = "submit_plan"
PLAN_TTL = 15 * 60
TG_MAX_BYTES = 20 * 1024 * 1024  # Bot API download limit
MAX_TEXT = 20_000
MAX_FILES = 10
DISCOVER_MAX = 5
DISCOVER_DIRS = 60
BANK_FOLDER = COURSES_BANK

DISABLED = "LMS belum diaktifkan."
NO_CLIENT = "LMS tidak bisa dihubungi sekarang (token belum diset)."
NO_TASK = "Tidak ada tugas aktif yang cocok. Cek daftar dengan lms_tugas."
NO_ATTACHMENT = "Tidak ada file terlampir di pesan ini. Kirim file dengan caption, atau pakai file dari Drive."
NO_DRIVE = "File dari Drive belum aktif (DRIVE_ROOT_DIR kosong)."
PLAN_GONE = (
    "Rencana pengumpulan tidak ditemukan, sudah dipakai, atau kedaluwarsa. "
    "Tidak ada yang dikirim ke LMS. Mulai lagi dari pengecekan."
)
TOKEN_FAILED = "Token LMS ditolak. Tidak ada yang dikirim."
NET_UNKNOWN = (
    "Koneksi ke LMS terputus saat mengirim. Status akhir belum pasti, "
    "cek di LMS sebelum mencoba lagi."
)

VERIFY_UNKNOWN = (
    "Pengumpulan sudah dikirim, tapi status akhir tidak bisa dibaca dari LMS, jadi belum "
    "terkonfirmasi. Cek di LMS sebelum mengulang."
)


def _failed(step: str, text: str) -> str:
    """Failure text with a stable machine-readable step marker (read by the session trace)."""
    return f"Belum berhasil (langkah={step or 'persiapan'}). {text}"


def _sync(ctx: ToolContext) -> Any:
    return ctx.bot_data.get("lms_sync") if ctx.bot_data is not None else None


def _arg(args: dict, key: str) -> str:
    v = args.get(key)
    return v.strip() if isinstance(v, str) else ""


def _human(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    return f"{max(size // 1024, 1)} KB"


def _find_assignment(sync: Any, query: str) -> tuple[list, str | None]:
    items = [a for a in sync.store.list_assignments() if a.id.startswith("assign:")]
    return match_assignments(query, items), None


def _fmt_files(files: list[dict]) -> str:
    return ", ".join(f"{f['name']} ({_human(int(f['size']))})" for f in files)


def _recent_items(ctx: ToolContext) -> list[Any]:
    store = ctx.bot_data.get(RECENT_KEY) if isinstance(ctx.bot_data, dict) else None
    return store.items(ctx.chat_id) if store is not None else []


def _recent_find(ctx: ToolContext, selector: str) -> list[Any]:
    store = ctx.bot_data.get(RECENT_KEY) if isinstance(ctx.bot_data, dict) else None
    return store.find(ctx.chat_id, selector) if store is not None else []


def _drive_file(reader: DriveReader | None, rel: str) -> tuple[dict | None, str | None]:
    if reader is None:
        return None, NO_DRIVE
    try:
        fh, name, size, clean = reader.open_for_send(rel)
        fh.close()
    except DriveError as exc:
        return None, exc.message
    return {"name": name, "size": size, "ref": clean, "from": "drive", "origin": f"Drive: {clean}"}, None


def _item_file(reader: DriveReader | None, item: Any) -> tuple[dict | None, str | None]:
    """One recent attachment as a plan file: its saved Drive copy if readable, else Telegram."""
    for path in reversed(list(getattr(item, "uploads", {}).values())):
        found, _err = _drive_file(reader, path)
        if found is not None:
            return found, None
    name = item.name or (f"foto-{item.index}.jpg" if item.kind == "photo" else f"file-{item.index}")
    if int(item.size or 0) > TG_MAX_BYTES:
        return None, "File dari Telegram lebih dari 20 MB, tidak bisa diambil bot."
    return {
        "name": name, "size": int(item.size or 0), "ref": item.file_id, "from": "telegram",
        "origin": f"Telegram: {name} ({_human(int(item.size or 0))})",
    }, None


def _discover_drive(reader: DriveReader | None, course_name: str) -> list[dict]:
    """Newest files in the Drive folder of the course (courses/<matkul>), at most DISCOVER_MAX."""
    ref = course_ref(course_name)
    if reader is None or ref is None:
        return []
    try:
        _rel, root = reader.resolve(BANK_FOLDER)
        dirs = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False)][:DISCOVER_DIRS]
    except (DriveError, OSError):
        return []
    folders = [
        e.name for e in dirs
        if not SEMESTER_DIR.match(e.name.casefold()) and match_course(e.name, [ref]) is not None
    ]
    for sem in [e.name for e in dirs if SEMESTER_DIR.match(e.name.casefold())][:DISCOVER_DIRS]:
        try:  # courses/<semester>/<course>
            subs = [e.name for e in os.scandir(os.path.join(root, sem)) if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        folders += [f"{sem}/{n}" for n in subs[:DISCOVER_DIRS] if match_course(n, [ref]) is not None]
    found: list[tuple[float, str]] = []
    for name in folders:
        rel = f"{BANK_FOLDER}/{name}"
        try:
            _r, absolute = reader.resolve(rel)
            for entry in os.scandir(absolute):
                if entry.is_file(follow_symlinks=False):
                    found.append((entry.stat(follow_symlinks=False).st_mtime, f"{rel}/{entry.name}"))
        except (DriveError, OSError):
            continue
    out: list[dict] = []
    for _mtime, rel in sorted(found, reverse=True):
        info, _err = _drive_file(reader, rel)
        if info is not None:
            out.append(info)
        if len(out) >= DISCOVER_MAX:
            break
    return out


def _resolve_files(
    ctx: ToolContext, reader: DriveReader | None, args: dict, task: Any
) -> tuple[list[dict], str | None]:
    """The files to submit, or an error/guidance text. Several sources can be mixed."""
    files: list[dict] = []
    specs = [s for s in (args.get("files") or []) if isinstance(s, dict)][:MAX_FILES]
    legacy = _arg(args, "source") or "telegram"
    if not specs and legacy == "drive":
        specs = [{"source": "drive", "drive_path": _arg(args, "drive_path")}]
    for spec in specs:
        src = str(spec.get("source") or "").strip().lower()
        path = str(spec.get("drive_path") or "").strip()
        sel = str(spec.get("attachment") or "").strip()
        if src == "drive" or (path and not sel):
            found, err = _drive_file(reader, path)
            if found is None:
                return [], err
            files.append(found)
            continue
        att = getattr(ctx, "attachment", None)
        if sel:
            items = _recent_find(ctx, sel)
            if not items:
                return [], f"Lampiran '{sel[:60]}' tidak ada di sesi ini."
        elif att and not _recent_items(ctx):
            if int(att["size"]) > TG_MAX_BYTES:
                return [], "File dari Telegram lebih dari 20 MB, tidak bisa diambil bot."
            files.append(
                {"name": att["name"], "size": int(att["size"]), "ref": att["file_id"], "from": "telegram",
                 "origin": f"Telegram: {att['name']} ({_human(int(att['size']))})"}
            )
            continue
        else:
            items = _recent_items(ctx)[-1:]
        for item in items:
            found, err = _item_file(reader, item)
            if found is None:
                return [], err
            files.append(found)
    if files:
        return _dedupe(files), None
    if legacy != "drive":
        att = getattr(ctx, "attachment", None)
        if att:
            found = {"name": att["name"], "size": int(att["size"]), "ref": att["file_id"], "from": "telegram",
                     "origin": f"Telegram: {att['name']} ({_human(int(att['size']))})"}
            if found["size"] > TG_MAX_BYTES:
                return [], "File dari Telegram lebih dari 20 MB, tidak bisa diambil bot."
            others = [i for i in _recent_items(ctx) if i.file_id != att["file_id"]]
            if others:
                found["note"] = (
                    f"Ada {len(others)} lampiran lain di sesi ini yang belum ikut. Bila pengguna "
                    "ingin mengirim semuanya, panggil lagi dengan files=[{\"attachment\": \"semua\"}]."
                )
            return [found], None
        for item in _recent_items(ctx)[:MAX_FILES]:
            found, err = _item_file(reader, item)
            if found is None:
                return [], err
            files.append(found)
        if files:
            return _dedupe(files), None
    found_drive = _discover_drive(reader, task.course_name)
    if len(found_drive) == 1:
        return found_drive, None
    if found_drive:
        lines = "\n".join(f"- {f['ref']} ({_human(int(f['size']))})" for f in found_drive)
        return [], (
            "Tidak ada lampiran baru di sesi ini, tapi ada file di folder Drive matkul ini:\n" + lines +
            "\nTanyakan satu kali file mana yang dimaksud (boleh lebih dari satu), lalu panggil "
            "lms_tugas_cek dengan files=[{source: drive, drive_path}]. Jangan minta unggah ulang."
        )
    return [], NO_ATTACHMENT


def _dedupe(files: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for f in files:
        key = (f["from"], f["ref"])
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def _too_many(limit: int, files: list[dict]) -> str:
    return (
        f"Tugas ini hanya menerima {limit} file, tapi ada {len(files)} file: {_fmt_files(files)}. "
        "Tidak ada rencana pengumpulan yang dibuat dan tidak ada file yang diganti atau dibuang. "
        "Tawarkan ke pengguna: (1) gabungkan semua file jadi satu zip lalu kumpulkan zip itu, atau "
        f"(2) pilih {limit} file saja. Tanyakan satu kali pilihan mana."
    )


def _plan_files(plan: dict) -> list[dict]:
    files = plan.get("files")
    if isinstance(files, list):
        return [f for f in files if isinstance(f, dict)]
    if plan.get("kind") == "file" and plan.get("file_name"):  # plan made by an older version
        return [{
            "name": plan["file_name"], "size": plan.get("file_size", 0), "ref": plan.get("file_ref", ""),
            "from": plan.get("file_from", "telegram"), "origin": plan.get("origin", ""),
        }]
    return []


def _source_lines(plan: dict) -> list[str]:
    files = _plan_files(plan)
    if len(files) > 1:
        return [f"File ({len(files)}):"] + [f"{i}. {f['origin']}" for i, f in enumerate(files, 1)]
    return [f"Sumber: {plan['origin']}"]


def _load_plan(sync: Any, ctx: ToolContext) -> dict | None:
    raw = sync.store.get_state(PLAN_KEY)
    if not raw:
        return None
    try:
        plan = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(plan, dict):
        return None
    if int(ctx.now.timestamp()) - int(plan.get("ts", 0)) > PLAN_TTL:
        return None
    return plan


async def _rules_and_state(client: Any, assign_id: int, course_id: int):
    items = await client.assignments([course_id])
    item = find_assignment_item(items, assign_id)  # task ids carry the cmid
    if item is None:
        return None, None
    rules = sub.parse_rules(item)
    state = sub.parse_state(await client.submission_status(rules.id))
    return rules, state


def build_submit_tools(reader: DriveReader | None) -> list[Tool]:
    async def cek(ctx: ToolContext, args: dict) -> str:
        sync = _sync(ctx)
        if sync is None:
            return DISABLED
        client = sync.client
        if client is None:
            return NO_CLIENT
        matches, _ = _find_assignment(sync, _arg(args, "task"))
        if not matches:
            active = [a.name for a in sync.store.list_assignments() if a.id.startswith('assign:')]
            return NO_TASK + did_you_mean(_arg(args, 'task'), active) + (
                f" Tugas aktif: {', '.join(active[:5])}." if active else ""
            )
        if len(matches) > 1:
            lines = [f"- {a.name} ({a.course_name})" for a in matches[:8]]
            return "Ada beberapa tugas yang cocok, minta pengguna memperjelas:\n" + "\n".join(lines)
        task = matches[0]
        kind = _arg(args, "source") or "telegram"
        plan_files: list[dict] = []
        note = ""
        if kind == "text":
            text = _arg(args, "text")[:MAX_TEXT]
            source = sub.SubmitSource("text", text=text)
            origin = f"Teks online ({len(text)} karakter): {text[:80]}"
        elif kind in ("telegram", "drive", "session"):
            plan_files, err = _resolve_files(ctx, reader, args, task)
            if err:
                return err
            note = " ".join(f.get("note", "") for f in plan_files).strip()
            source = sub.SubmitSource(
                "file", plan_files[0]["name"], int(plan_files[0]["size"]), "",
                tuple((f["name"], int(f["size"])) for f in plan_files) if len(plan_files) > 1 else (),
            )
            origin = "; ".join(f["origin"] for f in plan_files)
        else:
            return "source harus telegram, drive, session, atau text."
        try:
            assign_id = int(task.id.split(":", 1)[1])
            rules, state = await _rules_and_state(client, assign_id, task.course_id)
        except LmsTokenError:
            return TOKEN_FAILED
        except LmsApiError as exc:
            return f"LMS menolak permintaan: {exc.detail or exc.code}"
        except LmsError:
            return "Gagal membaca aturan tugas dari LMS. Tidak ada yang dikirim."
        if rules is None:
            return "Tugas ini tidak ditemukan di LMS. Tidak ada yang dikirim."
        now_ts = int(ctx.now.timestamp())
        if source.kind == "file" and rules.file_enabled and len(plan_files) > rules.max_files:
            return _too_many(rules.max_files, plan_files)
        blockers = sub.check_submission(rules, state, source, now_ts)
        if blockers:
            return "Tidak bisa dikumpulkan:\n- " + "\n- ".join(blockers)
        plan_id = secrets.token_urlsafe(9)
        plan = {
            "id": plan_id,
            "ts": now_ts,
            "assign_id": assign_id,
            "course_id": task.course_id,
            "course": task.course_name,
            "name": task.name,
            "deadline_ts": task.deadline_ts,
            "kind": source.kind,
            "files": [
                {k: f[k] for k in ("name", "size", "ref", "from", "origin")} for f in plan_files
            ],
            "text": source.text,
            "origin": origin,
            "state": sub.describe_state(state),
            "late": sub.late_note(rules, now_ts),
            "final": rules.needs_final,
        }
        sync.store.set_state(PLAN_KEY, json.dumps(plan, ensure_ascii=False))
        return (
            f"Siap dikumpulkan. Tugas: {task.name} ({task.course_name}), deadline "
            f"{format_deadline(task.deadline_ts)}. Sumber: {origin}. "
            f"Status sekarang: {plan['state']} {plan['late']} {note} "
            f"Panggil lms_tugas_kumpul dengan plan_id={plan_id}; sistem akan meminta "
            "konfirmasi pengguna. Belum ada yang dikirim ke LMS."
        )

    def confirm_summary(ctx: ToolContext, args: dict) -> str | None:
        sync = _sync(ctx)
        if sync is None:
            return None
        plan = _load_plan(sync, ctx)
        if plan is None or plan.get("id") != args.get("plan_id"):
            return None
        action = "Simpan dan kirim final ke LMS" if plan["final"] else "Simpan/perbarui pengumpulan di LMS"
        lines = [
            "Kumpulkan tugas ke LMS?",
            f"Matkul: {plan['course']}",
            f"Tugas: {plan['name']}",
            f"Deadline: {format_deadline(plan['deadline_ts'])}",
            *_source_lines(plan),
            f"Status sekarang: {plan['state']}",
            f"Aksi: {action}",
        ]
        if plan["late"]:
            lines.append(plan["late"])
        return "\n".join(lines)

    async def kumpul(ctx: ToolContext, args: dict) -> str:
        sync = _sync(ctx)
        if sync is None:
            return DISABLED
        client = sync.client
        if client is None:
            return NO_CLIENT
        plan = _load_plan(sync, ctx)
        if plan is None or plan.get("id") != args.get("plan_id"):
            return PLAN_GONE
        sync.store.delete_state(PLAN_KEY)  # single use, before any network call
        plan_files = _plan_files(plan)
        source = sub.SubmitSource(
            plan["kind"],
            plan_files[0]["name"] if plan_files else "",
            int(plan_files[0]["size"]) if plan_files else 0,
            plan.get("text", ""),
            tuple((f["name"], int(f["size"])) for f in plan_files) if len(plan_files) > 1 else (),
        )

        async def opener(i: int) -> tuple[Any, str | None]:
            return await _open_source(ctx, reader, plan_files[i])

        try:
            rules, state = await _rules_and_state(client, plan["assign_id"], plan["course_id"])
            if rules is None:
                return "Tugas tidak ditemukan di LMS. Tidak ada yang dikirim."
            blockers = sub.check_submission(rules, state, source, int(ctx.now.timestamp()))
            if blockers:
                return "Ditolak sebelum upload:\n- " + "\n- ".join(blockers)
            result = await sub.perform_submit(
                client, rules, source, None, opener if source.kind == "file" else None, state
            )
        except LmsTokenError as exc:
            return _failed(getattr(exc, "step", ""), TOKEN_FAILED)
        except LmsApiError as exc:
            detail = sub.safe_detail(exc.detail or exc.code)
            return _failed(getattr(exc, "step", ""), f"LMS menolak: {detail}. Tidak ada klaim berhasil.")
        except LmsError as exc:
            step = getattr(exc, "step", "")
            if step == sub.STEP_VERIFY:
                return _failed(step, VERIFY_UNKNOWN)
            return _failed(step, NET_UNKNOWN)
        if result.ok:
            return "Berhasil. " + result.message
        return _failed(result.step, result.message)

    return [
        Tool(
            name="lms_tugas_cek",
            description=(
                "Periksa apakah sebuah tugas LMS bisa dikumpulkan SEBELUM mengirim: cek "
                "terkunci, cutoff, tipe dan ukuran file, serta status saat ini. Tidak mengubah "
                "apa pun di LMS. Sumber: telegram (file yang dilampirkan di pesan ini), drive "
                "(isi drive_path relatif dari root Drive), atau text (jawaban teks online). "
                "Nama tugas boleh singkatan atau salah ketik (mis. 'uas entre'); tanya pengguna "
                "hanya bila hasilnya menyebut beberapa tugas. Tanpa file disebut, lampiran dan file "
                "yang baru disimpan di sesi ini dipakai (bisa lebih dari satu), lalu folder Drive "
                "matkul dicari; jangan minta unggah ulang atau path lebih dulu. "
                "Sampaikan hasilnya ke pengguna lebih dulu. Hasilnya berisi plan_id untuk lms_tugas_kumpul."
            ),
            schema={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "Nama tugas dan/atau matkul, mis. 'UAS Pemrograman Web'.",
                        "minLength": 1,
                        "maxLength": 200,
                    },
                    "source": {"type": "string", "enum": ["telegram", "drive", "session", "text"]},
                    "drive_path": {"type": "string", "maxLength": 400},
                    "files": {
                        "type": "array",
                        "maxItems": MAX_FILES,
                        "description": (
                            "Beberapa file sekaligus (bila tugas mengizinkan). Tiap item: "
                            "{source: drive, drive_path} atau {attachment: nomor, nama, atau 'semua'}. "
                            "Kosong = lampiran sesi ini; bila tak ada, folder Drive matkul dicari otomatis."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string", "enum": ["telegram", "drive", "session"]},
                                "drive_path": {"type": "string", "maxLength": 400},
                                "attachment": {"type": "string", "maxLength": 120},
                            },
                        },
                    },
                    "text": {"type": "string", "maxLength": MAX_TEXT},
                },
                "required": ["task"],
            },
            risk=Risk.READ,
            handler=cek,
            status=agent_copy.STATUS_LMS,
            group=GROUP,
            timeout=60.0,
        ),
        Tool(
            name="lms_tugas_kumpul",
            description=(
                "Kumpulkan tugas ke LMS memakai plan_id dari lms_tugas_cek. Pengguna WAJIB "
                "menyetujui lewat tombol; kamu tidak bisa mengonfirmasi sendiri. Jangan "
                "pernah memanggil ini tanpa lms_tugas_cek lebih dulu. Tombol konfirmasi muncul "
                "otomatis. Jangan bilang sudah terkumpul kecuali hasil tool menyatakan tercatat "
                "di LMS; sampaikan alasan penolakan dari LMS apa adanya."
            ),
            schema={
                "type": "object",
                "properties": {
                    "plan_id": {"type": "string", "minLength": 8, "maxLength": 40}
                },
                "required": ["plan_id"],
            },
            risk=Risk.DESTRUCTIVE,
            handler=kumpul,
            status="📤 Kirim ke LMS…",
            group=GROUP,
            timeout=360.0,
            confirm_summary=confirm_summary,
        ),
    ]


async def _open_source(ctx: ToolContext, reader: DriveReader | None, plan: dict) -> tuple[Any, str | None]:
    """Open the file to upload. Returns (file object, None) or (None, error text)."""
    if plan.get("from") == "drive":
        if reader is None:
            return None, NO_DRIVE
        try:
            fh, _name, _size, _rel = reader.open_for_send(plan["ref"])
            return fh, None
        except DriveError as exc:
            return None, exc.message
    try:
        tg_file = await ctx.bot.get_file(plan["ref"])
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
    except Exception as exc:  # noqa: BLE001 - mapped to a user message
        log.warning("telegram file download failed: %s", type(exc).__name__)
        return None, "Gagal mengambil file dari Telegram. Tidak ada yang dikirim."
    if buf.getbuffer().nbytes > TG_MAX_BYTES:
        return None, "File dari Telegram terlalu besar. Tidak ada yang dikirim."
    buf.seek(0)
    return buf, None
