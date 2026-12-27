"""Native tool: open a Drive file as a Web App button (preview) in Telegram.

The tool result never contains the preview URL. The button rides on
``ToolContext.preview_buttons`` and is attached to the final answer by the handler.
"""
from __future__ import annotations

import logging
import os

from app.agent import preview as pv
from app.agent.tools import Risk, Tool, ToolContext
from app.drive import copy as C
from app.drive.reader import DriveError, DriveReader

log = logging.getLogger(__name__)

GROUP = "drive"
STATUS = "👁 Siapkan preview…"

ROUTINE_REFUSED = "Pratinjau tidak tersedia di rutinitas. Sebut nama file-nya saja, tanpa tombol."
OFF = (
    "Fitur pratinjau tidak aktif. Tawarkan mengirim file-nya dengan drive_send "
    "atau bacakan isinya lewat tool mcp_*."
)
FAILED = "{reason} Tawarkan mengirim file-nya dengan drive_send."
READY = (
    "Tombol {label} untuk {name} sudah disiapkan (berlaku {expires}). "
    "Jangan tulis URL; tombol ditampilkan otomatis di bawah jawabanmu."
)


def build_preview_tools(reader: DriveReader | None = None) -> list[Tool]:
    async def handler(ctx: ToolContext, args: dict) -> str:
        path = args.get("path") if isinstance(args.get("path"), str) else ""
        path = path.strip().strip("/")
        if ctx.mode != "chat":
            return ROUTINE_REFUSED
        service = ctx.bot_data.get("preview") if ctx.bot_data is not None else None
        if service is None or not getattr(service, "enabled", False):
            return OFF
        kind = pv.preview_type(path)
        if kind is None:
            return pv.UNSUPPORTED
        if reader is not None and reader.enabled:
            try:
                rel, absolute = reader.resolve(path)
            except DriveError as exc:
                return exc.message
            if not os.path.lexists(absolute):
                text = C.NOT_FOUND.format(path=rel)
                close = reader.close_matches(path)
                if close:
                    items = "\n".join(f"- {c}" for c in close)
                    text += "\n" + C.CLOSE_MATCHES.format(items=items)
                return text
            path = rel
        result = await service.request(path)
        if not result.ok:
            return FAILED.format(reason=result.reason or pv.GENERIC_FAIL)
        button = pv.attach(ctx, result, kind)
        if button is None:
            return "Tombol pratinjau sudah penuh untuk jawaban ini."
        name = result.filename or os.path.basename(path)
        return READY.format(label=button.label, name=name, expires=pv.EXPIRES_NOTE)

    return [
        Tool(
            name="drive_preview",
            description=(
                "Buka/baca/lihat file Drive di dalam Telegram lewat tombol Web App "
                "(PDF, Markdown, gambar, kode/teks, CSV, DOCX, XLSX). Isi path relatif "
                "dari root Drive (cari dulu dengan tool mcp_*). Tombol muncul otomatis "
                "di bawah jawaban; jangan tulis URL. Untuk mengirim file-nya ke chat "
                "pakai drive_send; tawarkan juga bila file tidak tersedia atau tidak didukung. "
                "Untuk materi LMS pakai lms_materi_ambil destination='preview'."
            ),
            schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path relatif file di Drive, mis. courses/pedoman-ta.pdf",
                        "minLength": 1,
                        "maxLength": 400,
                    },
                },
                "required": ["path"],
            },
            risk=Risk.READ,
            handler=handler,
            status=STATUS,
            group=GROUP,
            timeout=20.0,
        )
    ]
