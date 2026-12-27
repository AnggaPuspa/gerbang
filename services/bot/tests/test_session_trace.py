"""Session action trace: tools, confirmation card, Setuju/Batal and errors stay in the chat history."""
from __future__ import annotations

import json

from app.agent import context as chat_context
from app.agent import copy, trace
from app.agent.guard_retry import has_guard_note
from app.agent.guards import ToolRecord
from app.agent.handlers import agent_callback, agent_message
from app.agent.llm import LlmReply, ToolCall
from app.agent.runner import AgentRequest, AgentRunner
from app.agent.tools import Risk, Tool
from tests.conftest import FakeMessage, FakeQuery
from tests.test_agent_handlers_examples import Env, with_env

PATH = "Laporan/laporan-minggu-1.pdf"
URL = "https://bot.example.com/p/" + "A" * 40
SCHEMA = {"type": "object", "properties": {"q": {"type": "string"}}}


class Script:
    """Replies per call: items are LlmReply or an exception to raise. Records the messages seen."""

    def __init__(self, *items):
        self.items = list(items)
        self.seen: list[list[dict]] = []

    async def complete(self, messages, tools, *, need_vision=False, deadline):
        self.seen.append(json.loads(json.dumps(messages)))
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def call(name, **args):
    return LlmReply("", (ToolCall("c" + name, name, json.dumps(args)),), "nim")


def answer(text):
    return LlmReply(text, (), "nim")


def install(env: Env, llm):
    async def upload(ctx, args):
        return f"Tersimpan di Drive: {PATH}\nNama file: laporan.pdf\nPreview: {URL}"

    async def delete(ctx, args):
        return "ok"

    env.registry.register(
        Tool(name="drive_upload", description="u", schema=SCHEMA, risk=Risk.WRITE,
             handler=upload, status="s", group="drive")
    )
    env.registry.register(
        Tool(name="mcp_delete_path", description="d", schema={"type": "object", "properties": {"path": {"type": "string"}}},
             risk=Risk.DESTRUCTIVE, handler=delete, status="s", group="drive",
             confirm_summary=lambda ctx, a: f"Hapus {a.get('path')}")
    )
    env.agent.runner = AgentRunner(llm, env.registry, env.agent.config)


async def say(env: Env, text: str) -> FakeMessage:
    msg = FakeMessage(text)
    await agent_message(env.update(msg), env.context)
    return msg


async def tap(env: Env, data: str, msg: FakeMessage):
    await agent_callback(env.update(query=FakeQuery(data, msg)), env.context)


def history_text(messages) -> str:
    return "\n".join(m.get("content") or "" for m in messages if m["role"] == "assistant")


@with_env
async def test_saved_path_survives_even_when_the_answer_omits_it(env: Env):
    llm = Script(call("drive_upload", q="x"), answer("Sudah beres."), answer("Oke"))
    install(env, llm)
    await say(env, "simpan laporan ke drive")
    await say(env, "pakai file tadi")
    assert f"{trace.MARKER}\n- drive_upload berhasil path={PATH}" in history_text(llm.seen[-1])
    assert "http" not in history_text(llm.seen[-1])


@with_env
async def test_card_then_batal_keeps_request_and_records_cancellation(env: Env):
    llm = Script(call("mcp_delete_path", path="a/b.txt"), answer("ok"))
    install(env, llm)
    msg = await say(env, "hapus a/b.txt")
    token = msg.replies[0].reply_markup.inline_keyboard[0][1].callback_data.split(":")[-1]
    user, waiting = env.turns()
    assert user["content"] == "hapus a/b.txt"
    assert "mcp_delete_path menunggu_konfirmasi path=a/b.txt" in waiting["content"]
    await tap(env, f"ag:n:{token}", msg)
    await say(env, "ganti file-nya aja")
    rows = [m["content"] for m in llm.seen[-1][1:-1]]
    assert rows[0] == "hapus a/b.txt"
    assert copy.CONFIRM_CANCEL_CONTEXT_USER in rows
    assert any("mcp_delete_path dibatalkan path=a/b.txt" in r for r in rows)


@with_env
async def test_setuju_records_confirmed_trace_once(env: Env):
    llm = Script(call("mcp_delete_path", path="a/b.txt"))
    install(env, llm)
    msg = await say(env, "hapus a/b.txt")
    token = msg.replies[0].reply_markup.inline_keyboard[0][1].callback_data.split(":")[-1]
    await tap(env, f"ag:y:{token}", msg)
    rows = env.turns()
    assert len(rows) == 4
    assert rows[2]["content"] == copy.CONFIRM_CONTEXT_USER
    assert "mcp_delete_path berhasil path=a/b.txt" in rows[3]["content"]


@with_env
async def test_general_exception_after_write_persists_trace(env: Env):
    install(env, Script(call("drive_upload", q="x"), RuntimeError("boom")))
    msg = await say(env, "simpan laporan")
    assert msg.replies[0].text.startswith(copy.AGENT_BUSY) and PATH in msg.replies[0].text
    user, row = env.turns()
    assert user["content"] == "simpan laporan"
    assert f"drive_upload berhasil path={PATH}" in row["content"]
    assert "diputus" in row["content"]
    assert "boom" not in row["content"]


@with_env
async def test_no_tools_means_no_trace_and_one_pair_per_turn(env: Env):
    install(env, Script(answer("halo")))
    await say(env, "hai")
    assert env.turns() == [{"role": "user", "content": "hai"}, {"role": "assistant", "content": "halo"}]


@with_env
async def test_turn_with_tool_stores_exactly_one_pair(env: Env):
    install(env, Script(call("drive_upload", q="x"), answer("Sudah.")))
    await say(env, "simpan")
    user, row = env.turns()
    assert row["content"].startswith("Sudah.\n\n" + trace.MARKER)
    assert not has_guard_note(row["content"])


# ------------------------------------------------------------- unit level
def rec(name, text="", args=None, kind="result", writes=True):
    return ToolRecord(name, kind, text, writes, json.dumps(args or {}))


def test_references_per_tool():
    lines = trace.build_lines([
        rec("mcp_move_path", "ok", {"from": "a.txt", "to": "b/a.txt"}),
        rec("lms_tugas_cek", "Siap. plan_id=abcDEF123456", {"task": "UAS web"}),
        rec("memory_recall", "x", {"bank": "personal"}, writes=False),
        rec("mcp_search", json.dumps([{"path": f"p{i}.md"} for i in range(5)]), {"q": "x"}, writes=False),
        rec("mystery", "hasil", {}, writes=False),
        rec("note_save", "Catatan tersimpan: Notes/n.md", {"text": "isi rahasia"}),
    ])
    text = "\n".join(lines)
    assert "mcp_move_path berhasil path=a.txt->b/a.txt" in text
    assert "lms_tugas_cek berhasil plan=abcDEF123456 tugas=UAS web" in text
    assert "memory_recall berhasil bank=personal" in text
    assert "hasil=p0.md, p1.md, p2.md" in text and "p3.md" not in text
    assert "- mystery berhasil" in text
    assert "path=Notes/n.md" in text and "rahasia" not in text


def test_failed_status_caps_and_redaction():
    lines = trace.build_lines([rec("drive_upload", "Error: gagal", {"path": "x"}, kind="error")])
    assert "drive_upload gagal path=x" in lines[0]
    many = trace.build_lines([rec(f"t{i}", "ok", {"path": f"f{i}" + "z" * 300}) for i in range(20)])
    assert len(many) == trace.MAX_LINES and all(len(ln) <= trace.MAX_LINE for ln in many)
    (line,) = trace.build_lines([rec("drive_upload", f"Tersimpan di Drive: {PATH} {URL}", {})])
    assert "http" not in line and "/p/" not in line


@with_env
async def test_trace_survives_shortening_of_a_long_answer(env: Env):
    lines = trace.build_lines([rec("drive_upload", f"Tersimpan di Drive: {PATH}")])
    chat_context.append(env.store, "u" * 5000, "a" * 5000, env.clock.now(), lines)
    row = env.turns()[1]["content"]
    assert row.endswith(f"- drive_upload berhasil path={PATH}")
    assert len(row) < chat_context.MAX_CHARS + 400


@with_env
async def test_routine_mode_ignores_history_and_has_no_actions(env: Env):
    class L:
        async def complete(self, messages, tools, *, need_vision=False, deadline):
            assert [m["role"] for m in messages] == ["system", "user"]
            return answer("x")

    install(env, L())
    ctx = env.agent.runner._registry and _ctx(env)
    res = await env.agent.runner.run(
        AgentRequest("t", mode="routine", context=[{"role": "user", "content": "h"}]), ctx
    )
    assert res.actions == ()


def _ctx(env: Env):
    from app.agent.handlers import _tool_ctx

    return _tool_ctx(env.bot_data, None, 1, env.clock.now())
