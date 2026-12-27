"""Cache-stable prefix: static system message and tools, dynamic tail at the end."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app.agent.config import AgentConfig
from app.agent.prompts import LOCAL_TZ
from app.agent.runner import AgentRequest, AgentRunner
from app.agent.tools import ToolContext, ToolRegistry
from app.store import Store
from tests.test_agent_runner_examples import FakeClock, ScriptedLlm, call, make_tool, reply

T1 = datetime(2026, 1, 5, 8, 30, tzinfo=LOCAL_TZ)  # Senin
T2 = T1 + timedelta(minutes=7)
TAIL = "[Info saat ini]"


class FakeHs:
    cached_banks = ("personal", "app-alpha")
    discovery_degraded = False

    async def discover_banks(self, force=False):
        return self.cached_banks


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    try:
        yield s
    finally:
        s.close()


def registry(*names):
    r = ToolRegistry()
    for n in names:
        r.register(make_tool(n, "memory"))
    return r


def one_turn(reg, store, now, text="hai", script=None, mode="chat", bot_data=None, **cfg):
    llm = ScriptedLlm(script or [reply("ok")])
    runner = AgentRunner(llm, reg, AgentConfig(tool_filter=False, **cfg), clock=FakeClock(), now_fn=lambda: now)
    data = bot_data if bot_data is not None else {"store": store}
    ctx = ToolContext(bot_data=data, bot=None, chat_id=1, now=now)
    asyncio.run(runner.run(AgentRequest(text, mode=mode), ctx))
    return llm


def prefix(llm, i=0):
    c = llm.calls[i]
    return json.dumps([c["messages"][0], c["tools"]], sort_keys=False, ensure_ascii=False)


def test_prefix_is_byte_identical_two_turns_minutes_apart(store):
    reg = registry("memory_recall", "memory_retain")
    data = {"store": store, "hindsight": FakeHs()}  # same primer cache, no TTL refresh between turns
    a = one_turn(reg, store, T1, bot_data=data)
    b = one_turn(reg, store, T2, bot_data=data)
    assert prefix(a) == prefix(b)
    assert "Bank memori aktif: app-alpha, personal." in a.calls[0]["messages"][0]["content"]
    last_a, last_b = a.calls[0]["messages"][-1]["content"], b.calls[0]["messages"][-1]["content"]
    assert "Sekarang: Senin, 5 Januari 2026, 08:30 WITA." in last_a
    assert "Sekarang: Senin, 5 Januari 2026, 08:37 WITA." in last_b


def test_tail_has_weekday_so_relative_dates_resolve(store):
    nxt = datetime(2026, 1, 6, 23, 59, tzinfo=LOCAL_TZ)  # Selasa
    llm = one_turn(registry("memory_recall"), store, nxt)
    assert "Sekarang: Selasa, 6 Januari 2026, 23:59 WITA." in llm.calls[0]["messages"][-1]["content"]


def test_tail_only_on_first_user_message_not_per_iteration(store):
    reg = registry("memory_recall")
    script = [reply("", call("c1", "memory_recall")), reply("", call("c2", "memory_recall", '{"q": "x"}')), reply("selesai")]
    llm = one_turn(reg, store, T1, script=script)
    assert len(llm.calls) == 3
    for c in llm.calls:
        tails = [m for m in c["messages"] if isinstance(m.get("content"), str) and TAIL in m["content"]]
        assert len(tails) == 1 and tails[0] is c["messages"][1]
        assert c["messages"][0]["role"] == "system" and TAIL not in c["messages"][0]["content"]
    # earlier messages are never rewritten between iterations
    assert llm.calls[2]["messages"][:len(llm.calls[1]["messages"])] == llm.calls[1]["messages"]
    assert prefix(llm, 0) == prefix(llm, 2)


def test_tail_not_added_to_history_rows(store):
    hist = [{"role": "user", "content": "kemarin"}, {"role": "assistant", "content": "oke"}]
    llm = ScriptedLlm([reply("ok")])
    runner = AgentRunner(llm, registry("memory_recall"), AgentConfig(tool_filter=False), clock=FakeClock(), now_fn=lambda: T1)
    ctx = ToolContext(bot_data={"store": store}, bot=None, chat_id=1, now=T1)
    asyncio.run(runner.run(AgentRequest("lagi", context=hist), ctx))
    msgs = llm.calls[0]["messages"]
    assert msgs[1:3] == hist and TAIL in msgs[3]["content"]


def test_vision_message_keeps_list_content_with_tail_in_text_part(store):
    llm = ScriptedLlm([reply("ok")])
    runner = AgentRunner(llm, registry("memory_recall"), AgentConfig(tool_filter=False), clock=FakeClock(), now_fn=lambda: T1)
    ctx = ToolContext(bot_data={"store": store}, bot=None, chat_id=1, now=T1)
    asyncio.run(runner.run(AgentRequest("lihat", images=(b"x",)), ctx))
    content = llm.calls[0]["messages"][-1]["content"]
    assert [p["type"] for p in content] == ["text", "image_url"]
    assert content[0]["text"].startswith("lihat\n\n" + TAIL)


def test_routine_knows_time_through_its_tail(store):
    a = one_turn(registry("memory_recall"), store, T1, text="cek tugas", mode="routine")
    b = one_turn(registry("memory_recall"), store, T2, text="cek tugas", mode="routine")
    assert prefix(a) == prefix(b)
    system = a.calls[0]["messages"][0]["content"]
    assert "Mode rutinitas" in system and "Sekarang:" not in system
    assert "Sekarang: Senin, 5 Januari 2026, 08:30 WITA." in a.calls[0]["messages"][-1]["content"]


def test_tool_order_is_deterministic_regardless_of_registration_order():
    first = registry("zeta", "alpha", "mcp_b")
    second = registry("mcp_b", "zeta", "alpha")
    names = lambda r: [t["function"]["name"] for t in r.openai_tools(True)]  # noqa: E731
    assert names(first) == names(second) == ["alpha", "mcp_b", "zeta"]
    first.register(make_tool("mcp_a", "mcp"))  # a late dynamic registration (MCP refresh)
    assert names(first) == ["alpha", "mcp_a", "mcp_b", "zeta"]
    assert json.dumps(first.openai_tools(True)) == json.dumps(first.openai_tools(True))


def test_status_line_is_not_in_the_system_message(store):
    llm = one_turn(registry("memory_recall"), store, T1)
    assert "Layanan:" not in llm.calls[0]["messages"][0]["content"]
    assert "Layanan:" in llm.calls[0]["messages"][-1]["content"]
