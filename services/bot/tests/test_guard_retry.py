"""Guard auto-retry: one retry on unbacked claims, honest fallback, clean chat context."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

from app.agent import context as chat_context
from app.agent.config import AgentConfig
from app.agent.guard_retry import fallback_text, strip_guard_notes
from app.agent.guards import NOTE_PREFIX, ToolRecord, detect_unbacked_claims
from app.agent.handlers import _deliver, _remember_confirmed
from app.agent.confirm_format import format_confirmed_result
from app.agent.llm import LlmReply, ToolCall
from app.agent.runner import AgentRequest, AgentResult, AgentRunner
from app.agent.tools import Risk, Tool, ToolContext, ToolRegistry
from app.store import Store

NOW = datetime(2026, 1, 5, 8, 30, tzinfo=timezone(timedelta(hours=8)))
FALSE_CLAIM = "Folder bukti transfer sudah dihapus dari Drive."
SCHEMA = {"type": "object", "properties": {"path": {"type": "string"}}}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Llm:
    def __init__(self, replies, clock=None, tick=0.0):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []
        self.tools_seen: list[list] = []
        self.clock, self.tick = clock, tick

    async def complete(self, messages, tools, *, need_vision=False, deadline):
        self.calls.append(json.loads(json.dumps(messages)))
        self.tools_seen.append(tools)
        if self.clock:
            self.clock.t += self.tick
        r = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        return r


def say(text):
    return LlmReply(text, (), "t")


def call(name, **args):
    return LlmReply("", (ToolCall("c1", name, json.dumps(args)),), "t")


def registry():
    async def ok(ctx, args):
        return "Berhasil: ok"

    reg = ToolRegistry()
    reg.register(Tool("mcp_delete_path", "d", SCHEMA, Risk.DESTRUCTIVE, ok, "s",
                      describe=lambda a: f"Hapus {a.get('path')}", group="drive"))
    reg.register(Tool("note_save", "n", SCHEMA, Risk.WRITE, ok, "s", group="notes"))
    reg.register(Tool("drive_send", "n", SCHEMA, Risk.WRITE, ok, "s", group="drive"))
    return reg


def run(llm, text="hapus folder bukti transfer", clock=None, mode="chat", **cfg):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(os.path.join(tmp, "b.db"))
        ctx = ToolContext(bot_data={"store": store}, bot=None, chat_id=1, now=NOW)
        runner = AgentRunner(llm, registry(), AgentConfig(**cfg), clock=clock or Clock(),
                             now_fn=lambda: NOW)
        try:
            return asyncio.run(runner.run(AgentRequest(text, mode=mode), ctx))
        finally:
            store.close()


def test_a_retry_leads_to_confirmation_card():
    llm = Llm([say(FALSE_CLAIM), call("mcp_delete_path", path="bukti"), say("x")])
    res = run(llm)
    assert res.pending is not None and res.pending.tool == "mcp_delete_path"
    assert "sudah dihapus" not in res.text and not res.guard_fallback
    assert len(llm.calls) == 2  # exactly one retry
    assert llm.tools_seen[0] == llm.tools_seen[1]
    retry_msgs = llm.calls[1]
    assert retry_msgs[-2] == {"role": "assistant", "content": FALSE_CLAIM}
    assert retry_msgs[-1]["role"] == "user" and "SEKARANG" in retry_msgs[-1]["content"]


def test_b_second_claim_gives_honest_fallback_only():
    llm = Llm([say(FALSE_CLAIM)])
    res = run(llm)
    assert len(llm.calls) == 2 and res.guard_fallback and res.pending is None
    assert res.text.count("Catatan:") == 0 and "sudah dihapus" not in res.text
    assert res.text.startswith("Aku belum benar-benar menghapus")


def test_c_model_written_notes_are_stripped_once():
    note = f"{NOTE_PREFIX} untuk aksi x, jadi anggap belum dilakukan."
    res = run(Llm([say(f"Halo.\n\n{note}\n\n{note}")]), text="halo")
    assert res.text == "Halo."
    assert strip_guard_notes(strip_guard_notes(f"a\n{note}\n{note}")) == "a"
    # claim + model-written note on the retry path never duplicates the note
    res = run(Llm([say(f"{FALSE_CLAIM}\n{note}\n{note}")]))
    assert res.text.count("Catatan:") == 0


def test_d_backed_claim_needs_no_retry():
    llm = Llm([call("note_save", path="a"), say("Sudah disimpan."), say("x")])
    res = run(llm, text="simpan catatan ini")
    assert len(llm.calls) == 2 and "Catatan:" not in res.text and not res.guard_fallback


def test_e_plain_conversation_no_retry():
    llm = Llm([say("Halo! Ada yang bisa dibantu?")])
    res = run(llm, text="halo")
    assert len(llm.calls) == 1 and res.text == "Halo! Ada yang bisa dibantu?"


def test_f_other_successful_tool_of_same_kind_backs_claim():
    recs = [ToolRecord("mcp_remove_x", "result", "Berhasil", True)]
    assert detect_unbacked_claims(FALSE_CLAIM, "hapus folder", recs) == []
    assert detect_unbacked_claims(FALSE_CLAIM, "hapus folder", []) == ["delete"]


def test_g_pending_card_counts_as_backed():
    recs = [ToolRecord("mcp_delete_path", "confirm", "Butuh konfirmasi", True)]
    assert detect_unbacked_claims(FALSE_CLAIM, "hapus folder", recs) == []


def test_h_no_time_left_goes_straight_to_fallback():
    clock = Clock()
    llm = Llm([say(FALSE_CLAIM)], clock=clock, tick=89.0)  # 1s of 90s left after call 1
    res = run(llm, clock=clock)
    assert len(llm.calls) == 1 and res.guard_fallback


def test_h_no_step_left_goes_straight_to_fallback():
    llm = Llm([say(FALSE_CLAIM)])
    res = run(llm, max_steps=1)
    assert len(llm.calls) == 1 and res.guard_fallback


@pytest.mark.parametrize("claim,req,phrase", [
    ("File sudah dihapus.", "hapus file", "menghapus"),
    ("Sudah tersimpan.", "simpan ini", "menyimpan"),
    ("File sudah dikirim.", "kirim file", "mengirim"),
    ("Tugas sudah dikumpulkan.", "kumpul tugas", "mengumpulkan"),
])
def test_i_each_kind_has_its_phrase(claim, req, phrase):
    res = run(Llm([say(claim)]), text=req)
    assert res.guard_fallback and f"belum benar-benar {phrase}" in res.text
    assert fallback_text(["delete"]).endswith("hapus <nama file>.")


def test_routine_mode_same_guard():
    res = run(Llm([say(FALSE_CLAIM)]), mode="routine")
    assert res.guard_fallback and "Catatan:" not in res.text


def test_j_k_context_sanitizes_legacy_and_keeps_confirmed():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(os.path.join(tmp, "b.db"))
        ts = int(NOW.timestamp())
        store.agent_turns_add(
            [("user", "hapus", ts), ("assistant", f"Sudah dihapus.\n\n{NOTE_PREFIX} dst", ts)], 40
        )
        _remember_confirmed(store, format_confirmed_result("lms_x", {}, "Selesai ok"), NOW)
        chat_context.append(store, "u", f"Jawab\n{NOTE_PREFIX} x", NOW)
        rows = chat_context.recent(store, NOW, 10, 12)
        blob = json.dumps(rows)
        assert NOTE_PREFIX not in blob and "Sudah dihapus" not in blob
        assert "Aksi terkonfirmasi berhasil" in blob
        store.close()


class Msg:
    def __init__(self):
        self.sent: list[str] = []

    async def reply_text(self, text, **kw):
        self.sent.append(text)


def test_guard_fallback_turn_stores_only_the_user_message():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(os.path.join(tmp, "b.db"))
        msg = Msg()
        res = AgentResult(fallback_text(["delete"]), guard_fallback=True)
        asyncio.run(_deliver(msg, store, res, context_user_text="hapus bukti", now=NOW, photo=False))
        rows = chat_context.recent(store, NOW, 10, 12)
        assert rows == [{"role": "user", "content": "hapus bukti"}] and msg.sent
        store.close()


def test_l_logs_contain_no_message_text(caplog):
    caplog.set_level(logging.DEBUG)
    run(Llm([say(FALSE_CLAIM)]))
    logs = caplog.text
    assert "guard retry" in logs and "guard fallback" in logs
    assert "bukti transfer" not in logs and "Folder" not in logs
