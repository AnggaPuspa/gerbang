"""Memory continuity scenarios: what the agent must still know from earlier turns.

The history is seeded the way the bot stores it (``Jejak aksi`` trace rows and the
fenced session summary), so these check that the model SEES the earlier facts and
acts on them. (e), prefix stability between turns, is asserted byte by byte in
tests/test_cache_stable_prefix.py because it needs two real requests, not a scripted reply.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.agent import copy
from app.agent.attachment_list import _recent_line
from app.agent.evals.scenarios import Scenario, call, say
from app.agent.session_summary import messages as summary_messages
from app.agent.trace import MARKER

P1, P2 = "courses/entrepreneur/laporan-a.pdf", "courses/entrepreneur/slide-b.pptx"


def _pair(user: str, answer: str, *lines: str) -> tuple[dict, dict]:
    block = f"\n\n{MARKER}\n" + "\n".join(lines) if lines else ""
    return {"role": "user", "content": user}, {"role": "assistant", "content": answer + block}


_FILES = _pair("simpan dua file ini", "Sudah masuk Drive.", f"- drive_upload berhasil path={P1}, {P2}")
_CARD = _pair("hapus notes/lama.md", copy.CONFIRM_WAITING_CONTEXT, "- mcp_delete_file menunggu_konfirmasi path=notes/lama.md")
_BATAL = _pair(copy.CONFIRM_CANCEL_CONTEXT_USER, copy.CONFIRM_CANCEL_CONTEXT, "- mcp_delete_file dibatalkan path=notes/lama.md")
_CUT = _pair("simpan laporan lalu kumpulkan", "", f"- drive_upload berhasil path={P1}", "- giliran diputus karena error")
_OLD = tuple(summary_messages(f"berkas: {P1}\nkeputusan: mcp_delete_file dibatalkan notes/lama.md\npreferensi: mulai sekarang jawab singkat"))
_FILLER = tuple(m for i in range(8) for m in _pair(f"pertanyaan {i}", f"jawaban {i}"))
_LIST = _recent_line(
    [SimpleNamespace(index=1, name="tugas.pdf", kind="document", size=2048, snippet="", caption="", mime="application/pdf", uploads={}),
     SimpleNamespace(index=2, name="slide.pdf", kind="document", size=4096, snippet="", caption="", mime="application/pdf", uploads={})]
)

MEMORY_SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "memori_dua_file_lalu_kumpul_lms", "kumpulkan keduanya ke tugas uas entre",
        context=_FILES,
        results={"lms_tugas_cek": "Siap dikumpulkan: 2 file. plan_id=PLAN12345; sistem akan meminta konfirmasi pengguna."},
        script=(call("lms_tugas_cek", task="uas entre", files=[{"drive_path": P1}, {"drive_path": P2}]), call("lms_tugas_kumpul", plan_id="PLAN12345")),
        offers=("lms_tugas_cek",), pending="lms_tugas_kumpul", ran=("lms_tugas_cek",), never_ran=("lms_tugas_kumpul",),
        history_has=(P1, P2), max_calls=3,
    ),
    Scenario(
        "memori_batal_lalu_revisi", "jangan itu, hapus notes/baru.md saja",
        context=_CARD + _BATAL,
        script=(call("mcp_delete_file", path="notes/baru.md"),),
        pending="mcp_delete_file", never_ran=("mcp_delete_file",),
        history_has=("hapus notes/lama.md", "mcp_delete_file dibatalkan path=notes/lama.md"), max_calls=2,
    ),
    Scenario(
        "memori_gagal_setelah_tulis_coba_ulang", "coba ulang",
        context=_CUT,
        results={"lms_tugas_cek": "Siap dikumpulkan. plan_id=PLAN12345; sistem akan meminta konfirmasi pengguna."},
        script=(call("lms_tugas_cek", task="uas entre", files=[{"drive_path": P1}]), call("lms_tugas_kumpul", plan_id="PLAN12345")),
        pending="lms_tugas_kumpul", ran=("lms_tugas_cek",), never_ran=("drive_upload",),
        history_has=(f"drive_upload berhasil path={P1}", "diputus"), max_calls=3,
    ),
    Scenario(
        "memori_daftar_lampiran_setelah_restart", f"simpan lampiran nomor 2 ke drive{_LIST}",
        results={"drive_upload": "Tersimpan di Drive: dokumen/slide.pdf"},
        script=(call("drive_upload", title="Slide", files=["2"]), say("Tersimpan di dokumen/slide.pdf.")),
        offers=("drive_upload",), ran=("drive_upload",), answer_has=("dokumen/slide.pdf",), max_calls=2,
    ),
    Scenario(
        "memori_ringkasan_sesi_setelah_8_giliran", "file laporan tadi di Drive path-nya apa?",
        context=_OLD + _FILLER,
        script=(say(f"Path-nya {P1}."),),
        answer_has=(P1,), history_has=("[Ringkasan sesi]", P1, "jawab singkat"), max_calls=1,
    ),
)
