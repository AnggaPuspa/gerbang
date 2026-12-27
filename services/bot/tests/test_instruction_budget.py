"""Instruction context budget and prompt hygiene (system prompt + tool schemas).

Measured on the restructured prompt (representative registry below, 32 tools,
AGENT_TOOL_FILTER=false i.e. every tool offered):

    before: chat prompt 1074 words / 7611 chars, schemas 19568 chars, total 27179 chars
    after:  chat prompt  673 words / 4624 chars, schemas 19010 chars, total 23634 chars
    (about 4 chars per token: schemas ~4750 tokens, prompt ~1150 tokens)

Budgets are the measured values plus 20 to 25 percent headroom, so normal growth does
not trip them but a return to a prompt full of micro rules does:

    system prompt words : 673 -> cap 820  (+22%)
    routine prompt words: 348 -> cap 430  (+24%)
    total chars         : 23634 -> cap 29000 (+23%)

The registry uses the real tool definitions plus four small MCP stand-ins. A real Drive
MCP server adds its own tool descriptions on top (not controlled by this repo).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from app.agent import behavior_rules
from app.agent.evals.world import base_tools
from app.agent.prompts import chat_system_prompt, routine_system_prompt
from app.agent.tools_preview import build_preview_tools

NOW = datetime(2026, 1, 5, 8, 30, tzinfo=timezone(timedelta(hours=8)))
CHAT = chat_system_prompt()
ROUTINE = routine_system_prompt()

CHAT_WORD_CAP = 820
ROUTINE_WORD_CAP = 430
TOTAL_CHAR_CAP = 29000

TOOLS = {t.name: t for t in base_tools() + build_preview_tools(None)}
BANKS = ("courses", "app-alpha", "wiki-beta", "quiz-gamma", "drive-hindsight-bridge", "notes")


def _schema_chars() -> int:
    spec = [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.schema}}
        for t in TOOLS.values()
    ]
    return len(json.dumps(spec, ensure_ascii=False, separators=(",", ":")))


def test_system_prompt_word_caps():
    assert len(CHAT.split()) <= CHAT_WORD_CAP
    assert len(ROUTINE.split()) <= ROUTINE_WORD_CAP


def test_total_instruction_budget_with_all_tools_offered():
    assert len(CHAT) + _schema_chars() <= TOTAL_CHAR_CAP


def test_bank_rules_stated_once():
    assert CHAT.count("-> bank personal") == 1
    assert CHAT.count("-> bank notes") == 1
    for t in TOOLS.values():
        if t.name.startswith("memory_"):
            text = t.description + json.dumps(t.schema, ensure_ascii=False)
            assert not any(b in text for b in BANKS), t.name
            assert "Aturan bank" not in text


def test_no_stale_drive_names():
    """Every drive_* / mcp_* / lms_* / memory_* name in the prompt or descriptions exists."""
    # mcp_* tools come from the Drive server at runtime; these are its real names.
    known = set(TOOLS) | {"mcp_delete_path", "mcp_move_path", "mcp_write_file", "drive_path"}  # drive_path is an argument
    texts = [CHAT, ROUTINE] + [t.description for t in TOOLS.values()]
    pattern = re.compile(r"\b((?:drive|memory|lms|mcp)_[a-z_]+)\b")
    for text in texts:
        for name in pattern.findall(text):
            assert name in known or name.endswith("_"), name
    assert "drive_*" not in CHAT and not any("drive_*" in t.description for t in TOOLS.values())


def test_micro_rules_live_in_tool_descriptions():
    d = {n: t.description for n, t in TOOLS.items()}
    assert "choice=<angka> tanpa query" in d["lms_materi_ambil"]
    assert "'kirim ke sini' -> telegram" in d["lms_materi_ambil"] and "both" in d["lms_materi_ambil"]
    assert "sebelum bilang soal tidak tersedia" in d["lms_tugas_detail"]
    assert "saran nama" in d["drive_send"]
    assert "tawarkan juga bila file tidak tersedia" in d["drive_preview"]
    assert "destination='preview'" in d["drive_preview"]
    assert "tercatat di LMS" in d["lms_tugas_kumpul"] and "tidak bisa mengonfirmasi" in d["lms_tugas_kumpul"]
    assert "Sampaikan hasilnya" in d["lms_tugas_cek"]
    assert "<hasil-baca-media>" in d["drive_upload"] and "usulan-nama" in d["drive_upload"]
    assert "tombol Buka" in d["note_save"]
    assert "tanpa menanyakan" in d["routine_create"] and "zona waktu bot" in d["routine_create"]
    assert "ruang dan dosen" in d["lms_jadwal"]
    assert "Pengumuman dosen" in d["lms_pengumuman"]
    # the prompt no longer repeats them
    for gone in ("choice=<angka>", "lms_tugas_cek", "<hasil-baca-media>", "usulan-nama", "note_save"):
        assert gone not in CHAT, gone


def test_behavior_rules_have_one_home():
    assert behavior_rules.render() in CHAT
    assert "Jangan tawarkan mengirim balik file yang baru diunggah" in CHAT
    assert "<lampiran-terbaru>" in CHAT and "semua lampiran" in CHAT
    assert CHAT.count("mengirim balik") == 1
    assert "mengirim balik" not in ROUTINE
    for t in TOOLS.values():
        assert "kirim balik" not in t.description


def test_prompt_has_no_personal_name():
    assert "Budi" not in CHAT and "Budi" not in ROUTINE
