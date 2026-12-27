"""Read attachments of one assignment into fenced text, entirely in memory."""
from __future__ import annotations

import logging
from typing import Any

from app.extract import ExtractionError
from app.lms_live.assign import Attachment
from app.lms_live.client import LmsLiveError
from app.lms_live.doc_text import kind_of
from app.lms_live.download import download_file
from app.lms_live.fence import fence
from app.lms_live.match import normalize
from app.lms_live.tools_common import ExtractTimeout, LiveContext, extract_text, show

log = logging.getLogger("bridge.lms_live")

NOTE_NO_LINK = "tidak bisa diunduh (tautan tidak aman atau tidak ada)"
NOTE_TOO_BIG = "dilewati karena ukurannya melebihi batas ({limit} MB)"
NOTE_UNSUPPORTED = "tipe file ini tidak bisa dibaca sebagai teks (gambar, scan, atau format lain)"
NOTE_EMPTY = "tidak ada teks yang bisa dibaca (mungkin hasil scan)"
NOTE_UNREADABLE = "file tidak bisa dibaca sebagai teks"
NOTE_TIMEOUT = "isi dokumen tidak dapat dibaca tepat waktu"
NOTE_FAILED = "gagal diunduh"
NOTE_SKIPPED = "tidak dibaca (batas {n} lampiran per panggilan)"


def select_attachments(atts: list[Attachment], sel: str) -> tuple[list[int], str | None]:
    """Indexes chosen by number or part of a file name; all when ``sel`` is empty."""
    if not sel:
        return list(range(len(atts))), None
    if sel.isdigit() and 1 <= int(sel) <= len(atts):
        return [int(sel) - 1], None
    words = normalize(sel)
    hit = [i for i, a in enumerate(atts) if words and words in normalize(a.name)]
    if not hit:
        return [], f"Lampiran '{show(sel, 60)}' tidak ditemukan. Pilih nomor 1-{len(atts)} atau sebagian nama file."
    return hit[:1], None


async def _read_one(ctx: LiveContext, att: Attachment) -> tuple[str, str]:
    """(fenced text or '', note)."""
    if not att.url:
        return "", NOTE_NO_LINK
    if att.size > ctx.max_bytes:
        return "", NOTE_TOO_BIG.format(limit=_mb(ctx))
    if kind_of(att.name) is None:
        return "", NOTE_UNSUPPORTED
    try:
        data = await download_file(ctx.client, att.url, ctx.max_bytes)
    except LmsLiveError as exc:
        if exc.user_message.startswith("Token LMS"):
            raise
        return "", NOTE_TOO_BIG.format(limit=_mb(ctx)) if exc.code == "toolarge" else NOTE_FAILED
    try:
        text = (await extract_text(ctx, data, att.name, ctx.text_chars + 1)).strip()
    except ExtractionError:
        return "", NOTE_UNREADABLE
    except ExtractTimeout:
        return "", NOTE_TIMEOUT
    finally:
        del data
    if not text:
        return "", NOTE_EMPTY
    return fence("lampiran", f"nama: {att.name}\n{text}", ctx.text_chars), ""


def _mb(ctx: LiveContext) -> str:
    return f"{ctx.max_bytes / (1024 * 1024):g}"


async def read_attachments(ctx: LiveContext, atts: list[Attachment], sel: str) -> list[dict[str, Any]]:
    """One entry per selected attachment: ``isi`` (fenced) or ``catatan`` (why not)."""
    chosen, error = select_attachments(atts, sel)
    if error:
        return [{"catatan": error}]
    out: list[dict[str, Any]] = []
    for n, index in enumerate(chosen):
        att = atts[index]
        entry: dict[str, Any] = {"nomor": index + 1, "nama": att.name}
        if n >= ctx.max_attach:
            entry["catatan"] = NOTE_SKIPPED.format(n=ctx.max_attach)
        else:
            text, note = await _read_one(ctx, att)
            entry["isi" if text else "catatan"] = text or note
        out.append(entry)
    return out
