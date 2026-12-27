"""Native Drive tool: send an existing Drive file to the user's Telegram chat.

Listing, searching, reading and writing Drive files is done by the Drive MCP tools.
"""
from __future__ import annotations

import logging

from app.agent.tools import Risk, Tool, ToolContext
from app.drive import copy as C
from app.drive.reader import DriveError, DriveReader
from app.drive.send import send_document

log = logging.getLogger(__name__)

GROUP = "drive"


def _human(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def build_drive_tools(reader: DriveReader) -> list[Tool]:
    async def handler(ctx: ToolContext, args: dict) -> str:
        path = args.get("path") if isinstance(args.get("path"), str) else ""
        caption = args.get("caption") if isinstance(args.get("caption"), str) else ""
        try:
            fh, name, size, rel = reader.open_for_send(path)
        except DriveError as exc:
            if exc.code == "not_found":
                close = reader.close_matches(path)
                if close:
                    items = "\n".join(f"- {c}" for c in close)
                    return exc.message + "\n" + C.CLOSE_MATCHES.format(items=items)
            return exc.message
        try:
            await send_document(ctx.bot, ctx.chat_id, fh, name, caption)
        except DriveError as exc:
            return exc.message
        finally:
            fh.close()
        return C.SENT.format(name=name, size=_human(size))

    return [
        Tool(
            name="drive_send",
            description=(
                "Kirim file yang SUDAH ADA di Drive ke chat Telegram pengguna. Isi path "
                "relatif dari root Drive (hasil pencarian/daftar dari tool mcp_*), tanpa "
                "awalan /drive. Hanya mengirim, tidak mengubah file. Untuk mencari atau "
                "membaca isi file pakai tool mcp_*. Dipakai juga untuk 'kirim file ke sini'. "
                "Bila hasilnya bilang tidak ketemu tapi memberi saran nama, pakai saran itu."
            ),
            schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path relatif file di Drive, mis. courses/laporan.pdf",
                        "minLength": 1,
                        "maxLength": 400,
                    },
                    "caption": {
                        "type": "string",
                        "description": "Opsional. Keterangan singkat untuk file.",
                        "maxLength": 200,
                    },
                },
                "required": ["path"],
            },
            risk=Risk.WRITE,
            handler=handler,
            status="📤 Kirim file…",
            group=GROUP,
            timeout=300.0,
        )
    ]
