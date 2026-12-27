"""Property test for the agent memory_retain tool (personal-agent task 5.4)."""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime

import httpx
from hypothesis import given, settings, strategies as st

from app.agent.tools import ToolContext, ToolRegistry
from app.agent.tools_memory import build_memory_tools
from app.memory.hindsight import HindsightReader, HindsightWriter

BASE = "http://hindsight.test"
BANK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
DISCOVERED_POOL = ["personal", "courses", "notes", "app-alpha", "quiz-gamma", "a.b_c-1"]
BAD_BANKS = ["", " ", "../x", "a/b", "-x", ".x", "a b", "x" * 129, "bank\u00e9", "\u65e5\u672c", "a;b", " personal"]

_unicode = st.text(alphabet=st.sampled_from(list("abc Ã©æ—¥æœ¬ðŸ˜€Ã± \t\n")), max_size=60)


@st.composite
def st_case(draw):
    discovered = draw(st.lists(st.sampled_from(DISCOVERED_POOL), unique=True, max_size=6))
    bank = draw(
        st.one_of(
            st.sampled_from(DISCOVERED_POOL),  # valid, maybe undiscovered
            st.sampled_from(["ghost", "other-bank", "x1"]),  # valid, undiscovered
            st.sampled_from(BAD_BANKS),  # invalid
            st.text(alphabet="ab-_./ Ã©", min_size=0, max_size=6),
        )
    )
    content = draw(
        st.one_of(
            st.just(""),
            st.text(alphabet=" \t\n", min_size=1, max_size=5),
            st.text(alphabet="ab", min_size=1, max_size=40),
            st.builds(lambda n: "x" * n, st.sampled_from([1, 3999, 4000])),
            st.builds(lambda n: "y" * n, st.sampled_from([4001, 4500])),
            _unicode,
            st.builds(lambda n: "Ã©æ—¥" * n, st.sampled_from([1000, 2000, 2001])),
            st.builds(lambda n: "  " + "z" * n + "  ", st.sampled_from([1, 3996, 4000])),
        )
    )
    context = draw(st.one_of(st.none(), st.just(""), st.text(alphabet="ab Ã©", max_size=200)))
    return discovered, bank, content, context


def _oracle_accepts(discovered, bank, content) -> bool:
    """Spec rule. The tool strips the bank id and the content before checking."""
    bank = bank.strip()
    return (
        BANK_RE.match(bank) is not None
        and bank in discovered
        and 1 <= len(content.strip()) <= 4000
    )


def _schema_rejects_raw(bank, content) -> bool:
    """The tool schema caps the RAW argument lengths (128 and 4000) before stripping.
    Padded input over those caps is refused (safe side, no POST)."""
    return len(bank) > 128 or len(content) > 4000


def _run_case(discovered, bank, content, context):
    posts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(request)
        path = request.url.path
        if path.endswith("/banks"):
            ids = list(discovered) + ["bad id/x"]  # an invalid id is never usable
            return httpx.Response(200, json={"banks": [{"bank_id": b} for b in ids]})
        if path.endswith("/memories"):
            return httpx.Response(200, json={"operation_id": "op-1"})
        return httpx.Response(404)

    async def go():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            reader = HindsightReader(BASE, "k", [], auto_discover=True, client=client)
            writer = HindsightWriter(reader)
            reg = ToolRegistry()
            for t in build_memory_tools(reader, writer):
                reg.register(t)
            args = {"content": content, "bank": bank}
            if context is not None:
                args["context"] = context
            ctx = ToolContext(bot_data={}, bot=None, chat_id=1, now=datetime(2025, 1, 1))
            return await reg.execute(
                ctx, "memory_retain", json.dumps(args),
                deadline=time.monotonic() + 30, tool_timeout=10, output_chars=2000,
            )
        finally:
            await client.aclose()

    outcome = asyncio.run(go())
    memory_posts = [r for r in posts if r.url.path.endswith("/memories")]
    return outcome, memory_posts


# Feature: personal-agent, Property 17: Retain only to known banks
@settings(max_examples=300, deadline=None)
@given(st_case())
def test_property_17_retain_only_to_known_banks(case):
    """**Validates: Requirements 5.2, 5.3**"""
    discovered, bank, content, context = case
    outcome, posts = _run_case(discovered, bank, content, context)
    accepted = _oracle_accepts(discovered, bank, content)
    if accepted and _schema_rejects_raw(bank, content):
        assert posts == [] and outcome.kind == "error" and outcome.text.strip()
    elif accepted:
        assert outcome.kind == "result", (outcome.text, len(content))
        assert len(posts) == 1
        req = posts[0]
        assert req.url.path.endswith(f"/banks/{bank.strip()}/memories")
        body = json.loads(req.content)
        assert body["async"] is True
        assert len(body["items"]) == 1
        item = body["items"][0]
        assert item["update_mode"] == "append"
        assert "agent" in item["tags"]
        assert "document_id" not in item and "document_id" not in body
        assert item["content"] == content.strip()
        assert bank.strip() in outcome.text
    else:
        assert posts == []
        assert outcome.text.strip() != ""
        assert outcome.text.startswith("Error") or outcome.kind == "error"

