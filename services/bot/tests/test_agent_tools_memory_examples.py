"""Example tests for the agent memory tools against a fake Hindsight."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime

import httpx
import pytest

from app.agent import copy
from app.agent.tools import Risk, ToolContext, ToolRegistry
from app.agent.tools_memory import NO_MATCH, build_memory_tools
from app.memory.hindsight import (
    BankNotAllowed,
    HindsightError,
    HindsightReader,
    HindsightWriter,
)

BASE = "http://hindsight.test"
KEY = "sk-secret-key-123"
BANKS = ["personal", "courses", "notes"]


class Fake:
    def __init__(self, *, down=False, reflect_body=None, retain_body=None, facts=None):
        self.calls: list[httpx.Request] = []
        self.down = down
        self.reflect_body = reflect_body if reflect_body is not None else {"text": "Ringkasan."}
        self.retain_body = retain_body if retain_body is not None else {"operation_id": "op-1"}
        self.facts = facts

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.down:
            raise httpx.ConnectError("boom")
        path = request.url.path
        if path.endswith("/banks"):
            return httpx.Response(200, json={"banks": [{"bank_id": b} for b in BANKS], "total": 3})
        if path.endswith("/memories/recall"):
            bank = path.split("/banks/")[1].split("/")[0]
            facts = self.facts if self.facts is not None else [
                {"id": f"{bank}-1", "text": f"fakta dari {bank}"}
            ]
            return httpx.Response(200, json={"results": facts})
        if path.endswith("/reflect"):
            return httpx.Response(200, json=self.reflect_body)
        if path.endswith("/memories"):
            return httpx.Response(200, json=self.retain_body)
        return httpx.Response(404)

    def bodies(self, suffix: str) -> list[dict]:
        return [json.loads(r.content) for r in self.calls if r.url.path.endswith(suffix) and r.method == "POST"]


def make(fake: Fake):
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    reader = HindsightReader(BASE, KEY, [], auto_discover=True, client=client)
    writer = HindsightWriter(reader)
    tools = {t.name: t for t in build_memory_tools(reader, writer)}
    return reader, writer, tools


def ctx() -> ToolContext:
    return ToolContext(bot_data={}, bot=None, chat_id=1, now=datetime(2025, 1, 1))


def run(tool, args: dict) -> str:
    return asyncio.run(tool.handler(ctx(), args))


def test_metadata():
    _, _, tools = make(Fake())
    # actionable-agent 5.1: memory_overview joined the set
    assert set(tools) == {"memory_banks", "memory_recall", "memory_reflect", "memory_retain",
                          "memory_overview"}
    assert tools["memory_retain"].risk is Risk.WRITE
    for name in ("memory_banks", "memory_recall", "memory_reflect", "memory_overview"):
        assert tools[name].risk is Risk.READ
    for t in tools.values():
        assert t.group == "memory"
        assert t.status == copy.STATUS_MEMORY
    reg = ToolRegistry()
    for t in tools.values():
        reg.register(t)


def test_bank_rules_are_not_duplicated_in_descriptions():
    """Bank rules are stated once, in the system prompt (test_agent_prompts.py)."""
    _, _, tools = make(Fake())
    for name in ("memory_recall", "memory_reflect", "memory_retain"):
        desc = json.dumps(tools[name].schema, ensure_ascii=False) + tools[name].description
        for word in ("courses", "app-alpha", "wiki-beta", "quiz-gamma",
                     "drive-hindsight-bridge", "notes", "Aturan bank"):
            assert word not in desc, (name, word)


def test_banks_lists_discovered():
    _, _, tools = make(Fake())
    assert run(tools["memory_banks"], {}) == "personal, courses, notes"


def test_recall_all_banks_plain_lines():
    fake = Fake()
    _, _, tools = make(fake)
    out = run(tools["memory_recall"], {"query": "apa"})
    lines = out.splitlines()
    assert len(lines) == 3 and all(line.startswith("- ") for line in lines)
    assert len(fake.bodies("/memories/recall")) == 3


def test_recall_one_bank_only():
    fake = Fake()
    _, _, tools = make(fake)
    out = run(tools["memory_recall"], {"query": "apa", "bank": "personal"})
    assert out == "- fakta dari personal"
    assert len(fake.bodies("/memories/recall")) == 1


def test_recall_caps_count_and_line_length():
    fake = Fake()
    orig = fake.handler

    def handler(request):
        if request.url.path.endswith("/memories/recall"):
            bank = request.url.path.split("/banks/")[1].split("/")[0]
            fake.calls.append(request)
            facts = [{"id": f"{bank}{i}", "text": "x" * 1000 + bank + str(i)} for i in range(10)]
            return httpx.Response(200, json={"results": facts})
        return orig(request)

    fake.handler = handler
    _, _, tools = make(fake)
    out = run(tools["memory_recall"], {"query": "q"})
    lines = out.splitlines()
    assert len(lines) == 12
    assert all(len(line) <= 300 for line in lines)


def test_recall_no_facts():
    _, _, tools = make(Fake(facts=[]))
    assert run(tools["memory_recall"], {"query": "q"}) == NO_MATCH


def test_reflect_text_and_answer_shapes():
    _, _, tools = make(Fake())
    assert run(tools["memory_reflect"], {"query": "q", "bank": "personal"}) == "Ringkasan."
    _, _, tools = make(Fake(reflect_body={"answer": "Jawab"}))
    assert run(tools["memory_reflect"], {"query": "q", "bank": "personal"}) == "Jawab"


def test_reflect_sends_budget_low():
    fake = Fake()
    _, _, tools = make(fake)
    run(tools["memory_reflect"], {"query": "q", "bank": "personal"})
    assert fake.bodies("/reflect") == [{"query": "q", "budget": "low"}]


def test_reflect_unexpected_shape():
    fake = Fake(reflect_body={"foo": 1})
    reader, _, tools = make(fake)
    with pytest.raises(HindsightError):
        asyncio.run(reader.reflect("personal", "q"))
    assert run(tools["memory_reflect"], {"query": "q", "bank": "personal"}).startswith("Error:")


def test_retain_append_tags_no_document_id():
    fake = Fake()
    _, _, tools = make(fake)
    out = run(tools["memory_retain"], {"content": "  Aku suka kopi  ", "bank": "personal", "context": "obrolan"})
    assert out == "Tersimpan di bank personal."
    (body,) = fake.bodies("/memories")
    assert body["async"] is True
    (item,) = body["items"]
    assert item["update_mode"] == "append"
    assert item["tags"] == ["agent"]
    assert item["content"] == "Aku suka kopi"
    assert item["context"] == "obrolan"
    assert "document_id" not in item
    assert "document_id" not in json.dumps(body)


def test_retain_omits_empty_context_and_returns_accepted():
    fake = Fake(retain_body={"success": True})
    _, writer, _ = make(fake)
    assert asyncio.run(writer.retain("personal", "isi")) == "accepted"
    assert "context" not in fake.bodies("/memories")[0]["items"][0]


def test_retain_returns_operation_id():
    _, writer, _ = make(Fake())
    assert asyncio.run(writer.retain("personal", "isi")) == "op-1"


def test_retain_context_truncated_to_200():
    fake = Fake()
    _, writer, _ = make(fake)
    asyncio.run(writer.retain("personal", "isi", "c" * 500))
    assert len(fake.bodies("/memories")[0]["items"][0]["context"]) == 200


def test_retain_only_discovered_banks():
    fake = Fake()
    reader, writer, tools = make(fake)
    with pytest.raises(BankNotAllowed):
        asyncio.run(writer.retain("ghost", "isi"))
    out = run(tools["memory_retain"], {"content": "isi", "bank": "ghost"})
    assert out.startswith("Error:")
    assert fake.bodies("/memories") == []


def test_retain_content_bounds():
    fake = Fake()
    _, writer, tools = make(fake)
    for bad in ("", "   ", "x" * 4001):
        with pytest.raises(ValueError):
            asyncio.run(writer.retain("personal", bad))
        assert run(tools["memory_retain"], {"content": bad, "bank": "personal"}).startswith("Error:")
    assert fake.bodies("/memories") == []
    asyncio.run(writer.retain("personal", "x" * 4000))
    assert len(fake.bodies("/memories")) == 1


def test_invalid_bank_names_rejected():
    fake = Fake()
    _, _, tools = make(fake)
    for bad in ("../x", "a/b", "-x", "a b", "x" * 129):
        assert run(tools["memory_recall"], {"query": "q", "bank": bad}).startswith("Error:")
        assert run(tools["memory_reflect"], {"query": "q", "bank": bad}).startswith("Error:")
        assert run(tools["memory_retain"], {"content": "c", "bank": bad}).startswith("Error:")
    assert not any(r.url.path.endswith(("/recall", "/reflect", "/memories")) for r in fake.calls)


def test_hindsight_down_messages():
    _, _, tools = make(Fake(down=True))
    # discovery falls back to the profile bank, so calls proceed and then fail
    assert run(tools["memory_recall"], {"query": "q", "bank": "personal"}) == "Error: memori tidak bisa dijangkau."
    assert run(tools["memory_reflect"], {"query": "q", "bank": "personal"}) == "Error: memori tidak bisa dijangkau."
    assert run(tools["memory_retain"], {"content": "c", "bank": "personal"}) == "Error: memori tidak bisa dijangkau."


def test_registry_cuts_reflect_output():
    _, _, tools = make(Fake(reflect_body={"text": "y" * 5000}))
    reg = ToolRegistry()
    for t in tools.values():
        reg.register(t)
    out = asyncio.run(
        reg.execute(ctx(), "memory_reflect", json.dumps({"query": "q", "bank": "personal"}),
                    deadline=time.monotonic() + 30, tool_timeout=10, output_chars=100)
    )
    assert out.kind == "result" and out.text.endswith("[dipotong]")


def test_no_secrets_in_logs(caplog):
    caplog.set_level(logging.DEBUG)
    _, _, tools = make(Fake(down=True))
    run(tools["memory_retain"], {"content": "RAHASIA-ISI", "bank": "personal"})
    run(tools["memory_recall"], {"query": "RAHASIA-QUERY"})
    text = caplog.text
    assert KEY not in text and "RAHASIA-ISI" not in text and "RAHASIA-QUERY" not in text
