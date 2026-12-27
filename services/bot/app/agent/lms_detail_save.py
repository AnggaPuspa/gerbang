"""Save one read assignment attachment to Drive for ``lms_tugas_detail``.

Target folder ``courses/_materi/<matkul>/soal/``: ``_materi`` is the bot-managed
folder (ignored by /matkul, same convention as ``lms_materi_ambil``) and is not under
``courses/_lms``, which must never be written. The final path comes from the
server (``on_conflict=rename``). Nothing here logs names, paths or content.
"""
from __future__ import annotations

import logging
import os
from typing import Any, AsyncIterator

from app.agent.preview_auto import attach_saved
from app.agent.tools_lms_files import clean_filename
from app.config import COURSES_BANK
from app.lms.materials import course_dir
from app.naming import (
    ALLOWED_EXTENSIONS,
    build_upload_filename,
    clean_timestamps,
    is_generic_filename,
)
from app.uploads.client import UploadError
from app.uploads.fence import safe_name

log = logging.getLogger(__name__)

SLICE = 64 * 1024
BASE = f"{COURSES_BANK}/_materi"
FORBIDDEN_PREFIX = f"{COURSES_BANK}/_lms"

NO_UPLOADER = "Penyimpanan ke Drive belum aktif (DRIVE_MCP_BASE_URL/TOKEN kosong)."
ROUTINE_NOTE = "Penyimpanan ke Drive tidak tersedia di rutinitas."
NOTHING = "Tidak ada lampiran yang bisa disimpan ke Drive."
SAVE_HEAD = "Simpan ke Drive:\n"
SAVED_MARK = ": tersimpan di Drive: "
BUTTON_NOTE = "Tombol Buka sudah disiapkan; jangan tulis URL."


def save_succeeded(text: str) -> bool:
    """True when the final "Simpan ke Drive" block reports at least one stored file.

    Only the last block counts, so text copied from an assignment cannot fake it.
    """
    _, sep, block = text.rpartition("\n" + SAVE_HEAD)
    return bool(sep) and SAVED_MARK in block


def target_folder(course_name: str) -> str:
    return f"{BASE}/{course_dir(course_name)}/soal"


def target_name(original: str, task_name: str, mime: str) -> str | None:
    """Clean file name with an allowed extension, never a timestamp. None to skip."""
    name = clean_filename(original)
    if is_generic_filename(original):
        name = clean_filename(
            build_upload_filename(original_name=original, title=task_name, mime_or_ext=mime or None)
        )
    stem, ext = os.path.splitext(name)
    stem = clean_timestamps(stem).strip(" .-_") or "soal"
    ext = ext.lower()
    if ext not in ALLOWED_EXTENSIONS:
        return None
    return clean_filename(stem + ext)


def _factory(data: bytes):
    async def gen() -> AsyncIterator[bytes]:
        for i in range(0, len(data), SLICE):
            yield data[i : i + SLICE]

    return gen


async def save_attachment(
    ctx: Any, uploader: Any, data: bytes, original: str, mime: str, course: str, task: str
) -> str:
    """Upload one attachment and return a one-line Indonesian report. Never raises
    except for cancellation."""
    label = safe_name(original)
    name = target_name(original, task, mime)
    if name is None:
        return f"{label}: tidak disimpan (tipe file tidak diizinkan)."
    path = f"{target_folder(course)}/{name}"
    if path.startswith(FORBIDDEN_PREFIX):
        return f"{label}: tidak disimpan (folder tujuan tidak valid)."
    try:
        result = await uploader.upload(path, _factory(data), len(data))
    except UploadError as exc:
        return f"{label}: gagal disimpan ke Drive. {exc.message}"
    except Exception as exc:  # noqa: BLE001 - keep the reading
        log.warning("lms detail save failed: %s", type(exc).__name__)
        return f"{label}: gagal disimpan ke Drive."
    out = f"{label}{SAVED_MARK}{result.path}"
    if result.path != result.requested_path:
        out += " (nama sudah dipakai, otomatis diberi akhiran; tidak ada file yang ditimpa)"
    if await attach_saved(ctx, result.path):
        out += f". {BUTTON_NOTE}"
    return out
