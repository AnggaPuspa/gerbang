"""A turn that fails after a successful write tool keeps a short factual record of it."""
from __future__ import annotations

import json

from app.agent import context as chat_context
from app.agent import copy, outcomes, trace
from app.agent.guard_retry import has_guard_note
from app.agent.guards import ToolRecord, detect_unbacked_claims
from app.agent.handlers import agent_message
from app.agent.llm import AgentTimeout, AgentUnavailable, LlmReply, ToolCall
from app.agent.runner import AgentRunner
from app.agent.tools import Risk, Tool
from tests.conftest import FakeMessage
from tests.test_agent_handlers_examples import Env, with_env

PATH = "Laporan/laporan-minggu-1.pdf"
URL = "https://bot.example.com/p/" + "A" * 40


def _rec(name="drive_upload", kind="result", text=f"Tersimpan di Drive: {PATH}\nNama file: x.pdf", writes=True):
    return ToolRecord(name, kind, text, writes)


# ------------------------------------------------------------------ helper
def test_actions_only_from_successful_writes():
    recs = [
        _rec(),
        _rec("drive_list", "result", "a.txt", writes=False),
        _rec("note_save", "error", "Error: gagal", writes=True),
    ]
    assert outcomes.completed_actions(recs) == (f"Tersimpan di Drive: {PATH}",)
    assert outcomes.completed_actions([]) == ()


def test_actions_have_no_urls_and_are_capped():
    text = f"Tersimpan di Drive: {PATH} {URL} https://x.example/y"
    (line,) = outcomes.completed_actions([_rec(text=text)])
    assert "http" not in line and "/p/" not in line
    long = outcomes.completed_actions([_rec(text="Tersimpan: " + "a" * 500)])
    assert len(long[0]) <= outcomes.MAX_LINE
    many = outcomes.completed_actions([_rec(text=f"Tersimpan: f{i}") for i in range(20)])
    assert len(many) == outcomes.MAX_ACTIONS and many[-1] == "Tersimpan: f19"


def test_context_row_is_not_a_guard_note_nor_unbacked_claim():
    row = chat_context.assistant_row("", trace.build_lines([_rec()], cut=True))
    assert row.startswith(trace.MARKER) and PATH in row
    assert not has_guard_note(row)
    assert detect_unbacked_claims(row, "coba ulang i", []) == []


# --------------------------------------------------------------- end to end
class UploadThenFailLlm:
    """Step 1 calls drive_upload; step 2 fails. Later turns answer and record their messages."""

    def __init__(self, failure):
        self.failure = failure
        self.n = 0
        self.seen: list[list[dict]] = []

    async def complete(self, messages, tools, *, need_vision=False, deadline):
        self.seen.append(json.loads(json.dumps(messages)))
        self.n += 1
        if self.n == 1:
            return LlmReply("", (ToolCall("c1", "drive_upload", json.dumps({"q": "x"})),), "nim")
        if self.n == 2 and self.failure is not None:
            raise self.failure
        return LlmReply("Sudah, file tersimpan.", (), "nim")


def _install(env: Env, llm, *, with_write=True):
    async def upload(ctx, args):
        return f"Tersimpan di Drive: {PATH}\nNama file: laporan.pdf\nPreview: {URL}"

    async def lookup(ctx, args):
        return "kosong"

    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    env.registry.register(
        Tool(name="drive_upload", description="u", schema=schema,
             risk=Risk.WRITE if with_write else Risk.READ, handler=upload, status="s", group="drive")
    )
    env.agent.runner = AgentRunner(llm, env.registry, env.agent.config)


async def _say(env: Env, text: str) -> FakeMessage:
    msg = FakeMessage(text)
    await agent_message(env.update(msg), env.context)
    return msg


@with_env
async def test_failed_turn_after_upload_is_remembered_and_retry_sees_it(env: Env):
    llm = UploadThenFailLlm(AgentUnavailable("x"))
    _install(env, llm)
    msg = await _say(env, "upload laporan ke drive")
    (reply,) = msg.replies
    assert reply.text.startswith(copy.AGENT_BUSY)
    assert PATH in reply.text and reply.text.count("\n") == 1
    assert "http" not in reply.text
    turns = env.turns()
    assert [t["role"] for t in turns] == ["user", "assistant"]
    assert turns[0]["content"] == "upload laporan ke drive"
    assert turns[1]["content"].startswith(trace.MARKER)
    assert PATH in turns[1]["content"] and "http" not in turns[1]["content"]

    msg2 = await _say(env, "Coba ulang i")
    assert msg2.replies[0].text.startswith("Sudah")
    retry_messages = llm.seen[-1]
    assert any(
        m["role"] == "assistant" and "Jejak aksi" in (m.get("content") or "") and PATH in m["content"]
        for m in retry_messages
    )


@with_env
async def test_timeout_after_upload_keeps_timeout_copy_plus_note(env: Env):
    _install(env, UploadThenFailLlm(AgentTimeout("x")))
    msg = await _say(env, "upload laporan")
    assert msg.replies[0].text.startswith(copy.AGENT_TIMEOUT)
    assert PATH in msg.replies[0].text
    assert len(env.turns()) == 2


@with_env
async def test_nothing_stored_and_plain_message_when_no_action_succeeded(env: Env):
    class FailFirst:
        async def complete(self, messages, tools, *, need_vision=False, deadline):
            raise AgentUnavailable("x")

    _install(env, FailFirst())
    msg = await _say(env, "halo")
    assert msg.replies[0].text == copy.AGENT_BUSY
    assert env.turns() == []


@with_env
async def test_read_only_tool_before_failure_is_traced_too(env: Env):
    _install(env, UploadThenFailLlm(AgentUnavailable("x")), with_write=False)
    msg = await _say(env, "cek drive")
    assert msg.replies[0].text == copy.AGENT_BUSY  # no write succeeded: no note for the user
    user, row = env.turns()
    assert user["content"] == "cek drive"
    assert row["content"].startswith(trace.MARKER) and PATH in row["content"]
