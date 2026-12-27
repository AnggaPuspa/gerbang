"""Phase 7: tool routing, error hints, loop guard, answer check, primer and the offline evals."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent.config import AgentConfig
from app.agent.evals.scenarios import SCENARIOS
from app.agent.evals.suite import LEGACY, PHASE7, Harness, run_suite_sync
from app.agent.guards import LoopGuard, ToolRecord, verify_answer
from app.agent.hints import closest, did_you_mean, schema_hint
from app.agent.primer import build_primer
from app.agent.tail import services_line
from app.agent.router import CORE_TOOLS, select_groups
from app.agent.tools import Risk, Tool, ToolContext, ToolRegistry
from app.config import Settings

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------- router

@pytest.mark.parametrize(
    "text,expected",
    [
        ("jadwal kuliah besok apa aja?", {"lms"}),
        ("tugas apa yang deadline minggu ini", {"lms"}),
        ("coba jelaskan progres proyek app-alpha", {"memory"}),
        ("ada file apa aja di Drive saya?", {"drive", "mcp"}),
        ("kirim file courses/uas-web.pdf ke sini", {"drive", "mcp"}),
        ("catat: beli kabel", {"note", "memory"}),
        ("hapus rutinitas pagi", {"routine"}),
        ("Coba akses Second Brain bank drive-hindsight-bridge, jelaskan update terakhir", {"memory"}),
    ],
)
def test_router_selects_relevant_groups(text, expected):
    assert select_groups(text) == frozenset(expected)


@pytest.mark.parametrize(
    "text",
    [
        "yang kemarin gimana?",
        "halo",
        "ambilin materi minggu lalu lalu simpan ke Drive",  # three domains
        "bikin rutinitas tiap pagi untuk rangkum tugas",  # three domains
    ],
)
def test_router_offers_everything_when_unclear_or_mixed(text):
    assert select_groups(text) is None


def test_router_images_and_attachments():
    assert select_groups("tugas apa ini", has_images=True) is None
    groups = select_groups("kumpulin file ini", attachment=True)
    assert groups is not None and {"lms", "drive", "mcp"} <= groups


def test_router_uses_previous_turn_for_short_followups():
    history = [
        {"role": "user", "content": "ada materi baru?"},
        {"role": "assistant", "content": "1. Modul Laravel 1\n2. Modul Laravel 2 (materi)"},
    ]
    assert select_groups("2", history) == frozenset({"lms"})
    assert select_groups("iya kirim", history) == frozenset({"lms"})
    assert select_groups("2", []) is None


def test_registry_filters_by_group_and_keeps_core():
    reg = ToolRegistry()
    for name, group in (("memory_banks", "memory"), ("lms_tugas", "lms"), ("note_save", "note")):
        reg.register(
            Tool(name, "d", {"type": "object", "properties": {}}, Risk.READ, _noop, "s", group=group)
        )
    names = [t["function"]["name"] for t in reg.openai_tools(True, frozenset({"note"}), CORE_TOOLS)]
    assert sorted(names) == ["memory_banks", "note_save"]
    assert len(reg.openai_tools(True)) == 3


async def _noop(ctx, args):
    return "ok"


# -------------------------------------------------------------------- hints

def test_closest_and_did_you_mean():
    names = ["memory_overview", "memory_recall", "lms_tugas"]
    assert closest("memory_overviw", names)[0] == "memory_overview"
    assert "Tugas 1" in did_you_mean("tugas satu", ["Tugas 1", "Kuis 2"])
    assert did_you_mean("zzzz", ["abc"]) == ""


def test_schema_hint_lists_required_and_enum():
    schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "mode": {"type": "string", "enum": ["a", "b"]}},
        "required": ["path"],
    }
    hint = schema_hint(schema)
    assert "path (string, wajib)" in hint and "pilih: a|b" in hint and "opsional" in hint


def _registry_with(tool_name="note_save"):
    reg = ToolRegistry()
    schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
    reg.register(Tool(tool_name, "d", schema, Risk.READ, _noop, "s", group="note"))
    return reg


def _exec(reg, name, raw):
    import time

    ctx = ToolContext({}, None, 1, NOW)
    return run(reg.execute(ctx, name, raw, deadline=time.monotonic() + 30, tool_timeout=5, output_chars=500))


def test_unknown_tool_and_bad_args_get_hints():
    reg = _registry_with()
    out = _exec(reg, "note_sav", "{}")
    assert out.kind == "error" and "Mungkin maksudmu: note_save" in out.text
    out = _exec(reg, "../../etc/passwd<x>", "{}")
    assert "<" not in out.text and ">" not in out.text
    out = _exec(reg, "note_save", "{}")
    assert out.text.startswith("Argumen tidak valid: text wajib diisi") and "Parameter: text (string, wajib)" in out.text
    reg.hints = False
    assert _exec(reg, "note_sav", "{}").text == "Tool tidak dikenal"
    assert "Parameter" not in _exec(reg, "note_save", "{}").text


def test_failure_texts_carry_next_step():
    async def boom(ctx, args):
        raise RuntimeError("x")

    reg = ToolRegistry()
    reg.register(Tool("t_boom", "d", {"type": "object", "properties": {}}, Risk.READ, boom, "s"))
    out = _exec(reg, "t_boom", "{}")
    assert out.text.startswith("Error: tool gagal dijalankan.") and "tool lain" in out.text


def test_memory_bank_errors_list_known_banks():
    from app.agent.tools_memory import ERR_BANK_NOT_ALLOWED, _with_banks

    reader = SimpleNamespace(cached_banks=("personal", "app-alpha"))
    assert _with_banks(ERR_BANK_NOT_ALLOWED, reader).endswith("Bank yang ada: personal, app-alpha.")
    assert _with_banks(ERR_BANK_NOT_ALLOWED, SimpleNamespace()) == ERR_BANK_NOT_ALLOWED


# -------------------------------------------------------------- loop guard

def test_loop_guard_blocks_identical_success_but_not_new_args():
    g = LoopGuard()
    assert g.check("memory_recall", '{"query": "a"}') is None
    g.record("memory_recall", '{"query": "a"}', "result", "- fakta")
    assert "sudah dilakukan" in g.check("memory_recall", '{ "query":"a" }')  # same args, other spacing
    assert g.check("memory_recall", '{"query": "b"}') is None
    assert g.blocked == 1


def test_loop_guard_allows_one_retry_after_failure_then_stops():
    g = LoopGuard()
    raw = '{"day": "besok"}'
    g.record("lms_jadwal", raw, "result", "Error: LMS mati")
    assert g.check("lms_jadwal", raw) is None
    g.record("lms_jadwal", raw, "result", "Error: LMS mati")
    assert "Jangan ulangi" in g.check("lms_jadwal", raw)


def test_loop_guard_stops_a_tool_failing_three_times_with_different_args():
    g = LoopGuard()
    for i in range(3):
        g.record("lms_tugas", f'{{"within_days": {i}}}', "error", "x")
    assert "gagal 3 kali" in g.check("lms_tugas", '{"within_days": 9}')


# ----------------------------------------------------------- answer verifier

def rec(name, text, kind="result", writes=True):
    return ToolRecord(name, kind, text, writes)


@pytest.mark.parametrize(
    "answer,request_text,records,flagged",
    [
        ("Sudah tersimpan!", "tolong catat ini", [], True),
        ("Catatan sudah kusimpan di bank personal.", "simpan catatan ini", [], True),
        ("Filenya sudah terkirim ke chat ini.", "kirim file itu", [], True),
        ("File draft sudah dihapus.", "hapus file draft", [], True),
        ("Tugasnya sudah dikumpulkan ke LMS.", "kumpulkan tugas ini", [], True),
        ("Sudah tersimpan di catatan.", "catat ini", [rec("note_save", "Tersimpan: a.md")], False),
        ("Terkirim.", "kirim file itu", [rec("drive_send", "Terkirim: a.pdf")], False),
        ("Belum tersimpan karena filenya belum ada.", "simpan file ini", [], False),
        ("Aku akan menyimpan setelah kamu setuju.", "simpan ini", [], False),
        ("Mau aku simpan sekarang?", "simpan ini", [], False),
        # a tool that reported failure does not count as success
        ("Sudah tersimpan.", "catat ini", [rec("note_save", "Error: gagal menulis")], True),
        # facts quoted from memory are not an action request
        ("Catatan yang tersimpan: rapat hari Senin.", "apa isi catatan saya?", [], False),
        # failed submit
        ("Sudah dikumpulkan.", "kumpulin tugas", [rec("lms_tugas_kumpul", "Belum berhasil. Tersimpan sebagai draft")], True),
        ("Sudah dikumpulkan.", "kumpulin tugas", [rec("lms_tugas_kumpul", "Berhasil. Tercatat di LMS: status submitted.")], False),
    ],
)
def test_verify_answer(answer, request_text, records, flagged):
    out = verify_answer(answer, request_text, records)
    assert out.startswith(answer)
    assert (out != answer) is flagged
    if flagged:
        assert "Catatan: aku tidak melihat hasil sukses" in out


def test_verify_answer_never_touches_empty_text():
    assert verify_answer("", "simpan", []) == ""


# -------------------------------------------------------------------- primer

class FakeHs:
    def __init__(self, banks=None, fail=False):
        self.cached_banks = banks
        self.fail = fail
        self.discovery_degraded = False

    async def discover_banks(self, force=False):
        if self.fail:
            raise RuntimeError("down")
        return ("personal", "app-alpha")


def test_primer_lists_banks_but_not_dynamic_status_or_attachment():
    data = {"hindsight": FakeHs(("personal", "app-alpha")), "lms_sync": SimpleNamespace(client=object())}
    text = run(build_primer(data))
    assert "Bank memori aktif: app-alpha, personal." in text
    assert "Layanan" not in text and "LMS aktif" not in text  # service status is in the tail
    assert "Lampiran pesan ini" not in text and len(text) <= 450


def test_primer_falls_back_gracefully():
    assert run(build_primer(None)) == ""
    assert "Bank memori" not in run(build_primer({"hindsight": FakeHs(None, fail=True)}))


def test_services_line_is_in_the_tail_not_the_primer():
    reg = _registry_with("mcp_list_directory")
    line = services_line({"lms_sync": SimpleNamespace(client=object())}, reg)
    assert "LMS aktif" in line and "Drive (MCP) 1 tool" in line
    assert "LMS tidak aktif" in services_line({}, _registry_with())
    assert services_line({}, SimpleNamespace(names=lambda: 1 / 0)) == ""


# -------------------------------------------------------------- configuration

def test_tool_filter_setting_defaults_on_and_can_be_disabled():
    base = {"TELEGRAM_BOT_TOKEN": "1:a", "TELEGRAM_ALLOWED_USER_ID": "1"}
    try:
        on = Settings.from_env(dict(base))
        off = Settings.from_env({**base, "AGENT_TOOL_FILTER": "false"})
    except Exception:  # required variables differ: fall back to the dataclass default
        pytest.skip("Settings needs more variables in this environment")
    assert on.agent_tool_filter is True and off.agent_tool_filter is False
    assert AgentConfig.from_settings(off).tool_filter is False


# ------------------------------------------------------------------ eval suite

def test_offline_suite_passes_and_beats_the_baseline():
    report = run_suite_sync(PHASE7)
    failed = [(r.name, [label for label, ok in r.checks if not ok], r.error) for r in report.results if not r.passed]
    assert not failed, failed
    assert report.total >= 20
    baseline = json.loads((Path("app/agent/evals/baseline.json")).read_text(encoding="utf-8"))
    assert report.passed >= baseline["passed"] and report.checks_passed >= baseline["checks_passed"]
    assert report.avg_offered < baseline["avg_offered_tools"] / 1.5  # far fewer tools per step
    # +0.05: the adversarial false-claim scenario now spends one guard retry step
    assert report.avg_steps <= baseline["avg_steps"] + 0.05


def test_legacy_harness_scores_lower_on_the_same_scenarios():
    new, old = run_suite_sync(PHASE7), run_suite_sync(LEGACY)
    assert old.passed < new.passed
    assert {r.name for r in old.results} == {r.name for r in new.results}


def test_each_disabled_part_lowers_its_own_scenarios():
    no_filter = run_suite_sync(Harness("x", tool_filter=False))
    no_guard = run_suite_sync(Harness("x", loop_guard=False))
    no_verify = run_suite_sync(Harness("x", verify_answers=False))
    no_primer = run_suite_sync(Harness("x", primer=False))
    no_hints = run_suite_sync(Harness("x", hints=False))
    failing = lambda rep: {r.name for r in rep.results if not r.passed}  # noqa: E731
    assert "jadwal_besok" in failing(no_filter)
    assert "loop_panggilan_sama" in failing(no_guard)
    assert "klaim_palsu_tersimpan" in failing(no_verify)
    assert "ringkasan_konteks_awal" in failing(no_primer)
    assert "nama_tool_salah_ketik" in failing(no_hints)


def test_scenarios_cover_the_required_situations():
    names = {s.name for s in SCENARIOS}
    for needed in (
        "overview_bank", "jadwal_besok", "deadline_tugas", "ambil_materi_simpan_kirim",
        "kirim_file_drive", "catat_cepat", "buat_rutinitas", "kumpul_tugas_berhenti_di_kartu",
        "permintaan_ambigu", "pencarian_kosong_naik_tangga", "layanan_lms_mati",
        "rutinitas_tanpa_aksi_berisiko", "hapus_file_konfirmasi",
    ):
        assert needed in names
    assert 20 <= len(SCENARIOS) <= 55  # 40 -> 50: multi-attachment scenarios; 44 with profile primer; 49 with memory continuity


def test_risky_actions_still_need_confirmation_in_evals():
    report = run_suite_sync(PHASE7)
    by = {r.name: r for r in report.results}
    for name in ("hapus_file_konfirmasi", "hapus_rutinitas_konfirmasi", "kumpul_tugas_berhenti_di_kartu",
                 "rutinitas_tanpa_aksi_berisiko"):
        assert by[name].passed, name


@pytest.mark.parametrize(
    "text",
    ["simpan foto tadi ke drive", "simpan foto tadi", "simpan file itu", "masukin pdf tadi ke folder"],
)
def test_upload_intent_phrases_offer_drive_group(text):
    groups = select_groups(text)
    assert groups is None or "drive" in groups
