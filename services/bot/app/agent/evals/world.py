"""A side-effect free copy of the agent's tools for evals.

Names, descriptions, schemas, groups and risk levels are the REAL ones, so tool
selection is measured on what the model really sees. Only the handlers are replaced
by canned results, so nothing touches Hindsight, the LMS, the Drive or Telegram.
"""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Callable

import httpx

from app.agent.tools import Risk, Tool, ToolContext, ToolRegistry
from app.agent.tools_drive import build_drive_tools
from app.agent.tools_lms import build_lms_tools
from app.agent.tools_lms_academic import build_lms_academic_tools
from app.agent.tools_lms_detail import build_lms_detail_tools
from app.agent.tools_lms_files import build_lms_file_tools
from app.agent.tools_lms_submit import build_submit_tools
from app.agent.tools_mcp import args_risk
from app.agent.tools_memory import build_memory_tools
from app.agent.tools_notes import build_note_tools
from app.agent.tools_routines import build_routine_tools
from app.agent.tools_upload import build_upload_tools
from app.drive.reader import DriveReader
from app.memory.hindsight import HindsightReader, HindsightWriter

PROFILE_FACTS = ("Pengguna suka jawaban singkat dan langsung ke inti.", "Pengguna kuliah di prodi Informatika.")
BANKS = ("personal", "drive-hindsight-bridge", "app-alpha", "wiki-beta", "quiz-gamma",
         "courses", "notes")

DEFAULT_RESULTS: dict[str, str] = {
    "memory_banks": "personal, drive-hindsight-bridge, app-alpha, wiki-beta, quiz-gamma, courses, notes",
    "memory_overview": 'Mental model "Status proyek" (segar, diperbarui 2026-12-20 18:00 UTC):\nFase 6 selesai.\n\nDokumen terbaru (urut waktu update):\n- 2026-12-23 17:00 UTC | pr9',
    "memory_recall": "- Keputusan: login memakai token sesi.\n- Fitur export laporan ditambahkan.",
    "memory_reflect": "Ringkasan singkat dari refleksi bank.",
    "memory_retain": "Tersimpan di bank personal.",
    "note_save": "Tersimpan: catatan/2026-12-23-1000.md",
    "lms_jadwal": "Jadwal Rabu:\n• 08:00-10:25 Pemrograman Web Lanjutan (Ruang 302) - Dr. Budi",
    "lms_tugas": "Tugas belum dikumpulkan (2):\n- UAS Pemrograman Web Lanjutan, deadline Jumat 08:00",
    "lms_materi": "Materi: Modul Laravel (Pemrograman Web)",
    "lms_materi_baru": "Materi baru (1):\n1. Pemrograman Web · Modul Laravel",
    "lms_materi_ambil": "Materi Modul Laravel.pdf disimpan di Drive: courses/_materi/pemrograman-web/Modul Laravel.pdf. Juga dikirim ke Telegram.",
    "lms_tugas_detail": "Tugas: UAS Entrepreneur\nMatkul: Entrepreneur\nDeadline: Jumat, 20 Des 2026 23:59 UTC\nStatus pengumpulan: belum dikumpulkan\nInstruksi tugas:\n<isi-tugas>\nBuat proposal bisnis 5 halaman.\n</isi-tugas>\nLampiran (1):\n1. soal-uas.pdf (pdf, 120 KB)",
    "lms_pengumuman": "Pengumuman terbaru:\n- 2026-12-22 | UTS dimajukan",
    "lms_quiz": "Quiz aktif/mendatang:\n- Quiz 1 | Pemrograman Web | sedang dibuka",
    "lms_nilai": "Nilai:\nPemrograman Web:\n  - Tugas 1: 85,00",
    "lms_status": "LMS: sync terakhir 08:00 UTC.",
    "lms_tugas_cek": "Siap dikumpulkan. plan_id=PLAN12345; sistem akan meminta konfirmasi pengguna.",
    "lms_tugas_kumpul": "Berhasil. Tercatat di LMS: status submitted.",
    "drive_send": "Terkirim: uas-web.pdf (1.0 MB).",
    "drive_upload": "Tersimpan di Drive: dokumen/laporan.pdf\nNama file: laporan.pdf",
    "routine_list": "Rutinitas: pagi (aktif)",
    "routine_create": "Rutinitas 'rangkum tugas' dibuat.",
    "routine_update": "Rutinitas diperbarui.",
    "routine_pause": "Rutinitas dijeda.",
    "routine_resume": "Rutinitas dilanjutkan.",
    "routine_run_now": "Rutinitas dijalankan.",
    "routine_delete": "Rutinitas dihapus.",
    "mcp_list_directory": "courses/\n  uas-web.pdf\n  checklist.md\nnotes/\n  draft-lama.md",
    "mcp_search_files": "courses/uas-web.pdf",
    "mcp_create_file": "File dibuat: courses/checklist-uas.md",
    "mcp_delete_file": "File dihapus.",
}

_PATH = {"type": "string", "description": "Path relatif dari root Drive"}


def _mcp_tools() -> list[Tool]:
    def mk(name: str, desc: str, props: dict, risk: Risk, risk_fn=None) -> Tool:
        return Tool(
            name=name,
            description="File/Drive: " + desc,
            schema={"type": "object", "properties": props},
            risk=risk,
            handler=_noop,
            status="🗂 Cari file…",
            group="mcp",
            risk_fn=risk_fn,
        )

    return [
        mk("mcp_list_directory", "Daftar isi folder di Drive.", {"path": _PATH}, Risk.READ),
        mk("mcp_search_files", "Cari file di Drive berdasarkan nama.",
           {"query": {"type": "string"}}, Risk.READ),
        mk("mcp_create_file", "Buat file baru di Drive (menolak menimpa).",
           {"path": _PATH, "content": {"type": "string"}, "overwrite": {"type": "boolean"}},
           Risk.WRITE, args_risk),
        mk("mcp_delete_file", "Hapus file di Drive.", {"path": _PATH}, Risk.DESTRUCTIVE),
    ]


async def _noop(ctx: ToolContext, args: dict) -> str:  # pragma: no cover - replaced
    return ""


_BASE: list[Tool] | None = None


def base_tools() -> list[Tool]:
    """The real tool definitions (cached)."""
    global _BASE
    if _BASE is None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
        reader = HindsightReader("http://eval.invalid", "k", [], auto_discover=False, client=client)
        _BASE = (
            build_memory_tools(reader, HindsightWriter(reader))
            + build_lms_tools()
            + build_lms_file_tools()
            + build_lms_academic_tools(grades=True)
            + build_submit_tools(None)
            + build_lms_detail_tools(None)
            + build_note_tools()
            + build_routine_tools({})
            + build_drive_tools(DriveReader("", send_max_bytes=1))
            + build_upload_tools(None, SimpleNamespace(drive_upload_max_mb=20))  # type: ignore[arg-type]
            + _mcp_tools()
        )
    return _BASE


class World:
    """Registry of stubbed tools plus a record of which handlers actually ran."""

    def __init__(self, results: dict[str, str] | None = None) -> None:
        self.results = {**DEFAULT_RESULTS, **(results or {})}
        self.executed: list[str] = []
        self.registry = ToolRegistry()
        for tool in base_tools():
            changes: dict[str, Any] = {"handler": self._stub(tool.name)}
            if tool.name == "lms_tugas_kumpul":
                changes["confirm_summary"] = lambda ctx, args: (
                    "Kumpulkan tugas ke LMS?\nMatkul: Pemrograman Web Lanjutan\n"
                    "Tugas: UAS Pemrograman Web\nSumber: Telegram: uas-web.pdf"
                )
            self.registry.register(replace(tool, **changes))

    def _stub(self, name: str) -> Callable[[ToolContext, dict], Any]:
        async def handler(ctx: ToolContext, args: dict) -> str:
            self.executed.append(name)
            return self.results.get(name, f"OK: {name} dijalankan.")

        return handler

    def total_tools(self) -> int:
        return len(self.registry.openai_tools(allow_destructive=True))

    def bot_data(self) -> dict:
        from app.store import Store

        async def discover_banks(force: bool = False) -> tuple[str, ...]:
            return BANKS

        async def recall(bank_id: str, query: str, max_tokens: int = 2048) -> list:
            return [SimpleNamespace(text=t) for t in PROFILE_FACTS]

        hindsight = SimpleNamespace(
            cached_banks=BANKS, discovery_degraded=False, discover_banks=discover_banks, recall=recall
        )
        lms = SimpleNamespace(client=object())
        return {"store": Store(":memory:"), "hindsight": hindsight, "lms_sync": lms}


def args_json(args: dict) -> str:
    return json.dumps(args, ensure_ascii=False)
