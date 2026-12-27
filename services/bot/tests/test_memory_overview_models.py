"""memory_overview reads Mental Models and recent documents, never a live reflect."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx
import pytest

from app.agent.tools import Risk, ToolContext
from app.agent.tools_memory import (
    ERR_BANK_INVALID,
    ERR_DOWN,
    NO_OVERVIEW,
    OVERVIEW_MAX_CHARS,
    build_memory_tools,
)
from app.memory.hindsight import HindsightReader, HindsightWriter

BASE = "http://hindsight.test"
BANKS = ["personal", "app-alpha", "drive-hindsight-bridge"]


class Fake:
    def __init__(self, *, models=None, docs=None, doc_text=None, recall=None, models_status=200,
                 docs_status=200, down=False, slow_models=False):
        self.models = models
        self.docs = docs
        self.doc_text = doc_text or {}
        self.recall = recall
        self.models_status = models_status
        self.docs_status = docs_status
        self.down = down
        self.slow_models = slow_models
        self.calls: list[httpx.Request] = []

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.down:
            raise httpx.ConnectError("boom")
        path = request.url.path
        if path.endswith("/banks"):
            return httpx.Response(200, json={"banks": [{"bank_id": b} for b in BANKS], "total": 3})
        if path.endswith("/mental-models"):
            if self.slow_models:
                await asyncio.sleep(5)
            if self.models_status != 200:
                return httpx.Response(self.models_status, json={})
            return httpx.Response(200, json={"items": self.models or [], "total": 0})
        if path.endswith("/memories/recall"):
            q = json.loads(request.content)["query"]
            return httpx.Response(200, json={"results": self.recall(q) if self.recall else []})
        if "/documents/" in path:
            doc_id = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"id": doc_id, "original_text": self.doc_text.get(doc_id, "")})
        if path.endswith("/documents"):
            if self.docs_status != 200:
                return httpx.Response(self.docs_status, json={})
            return httpx.Response(200, json={"items": self.docs or [], "total": 0})
        return httpx.Response(404)

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.calls]


def make(fake: Fake):
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    reader = HindsightReader(BASE, "k", [], auto_discover=True, client=client)
    return reader, {t.name: t for t in build_memory_tools(reader, HindsightWriter(reader))}


def run(tool, args):
    ctx = ToolContext(bot_data={}, bot=None, chat_id=1, now=datetime(2026, 1, 1))
    return asyncio.run(tool.handler(ctx, args))


def model(name="Status proyek", content="Fase 5 selesai.", stale=False, refreshed="2026-12-20T10:00:00Z"):
    return {"id": "m1", "name": name, "content": content, "is_stale": stale,
            "last_refreshed_at": refreshed}


def doc(i, updated, tags=None):
    return {"id": i, "updated_at": updated, "tags": tags or ["pr9"], "text_length": 400}


def test_fresh_mental_model_and_document_list_without_reflect_or_recall():
    fake = Fake(models=[model()], docs=[doc("pr9", "2026-12-23T09:00:00Z"), doc("pr8", "2026-12-01T09:00:00Z")])
    reader, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "drive-hindsight-bridge"})
    assert 'Mental model "Status proyek" (segar, diperbarui 2026-12-20 18:00 WITA)' in out
    assert "Fase 5 selesai." in out
    assert "- 2026-12-23 17:00 WITA | pr9 | pr9" in out
    assert out.index("pr9 |") < out.index("pr8 |")
    paths = fake.paths()
    assert not any(p.endswith("/reflect") or p.endswith("/memories/recall") for p in paths)
    assert not any("/documents/" in p for p in paths)  # model is fresh: no document bodies
    assert all(p.startswith("GET") or p.endswith("/banks") for p in paths)


def test_stale_model_pulls_newest_document_text():
    fake = Fake(
        models=[model(stale=True)],
        docs=[doc("pr9", "2026-12-23T09:00:00Z"), doc("pr8", "2026-12-01T09:00:00Z"), doc("pr7", "2026-11-01T09:00:00Z")],
        doc_text={"pr9": "Fase 6 jadwal LMS sudah selesai.", "pr8": "Fase 5 agent.", "pr7": "tidak diambil"},
    )
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha"})
    assert "stale, ada memori baru setelahnya" in out
    assert "Isi dokumen pr9:\nFase 6 jadwal LMS sudah selesai." in out
    assert "Isi dokumen pr8:" in out and "tidak diambil" not in out


def test_no_model_still_reads_documents():
    fake = Fake(models=[], docs=[doc("pr9", "2026-12-23T09:00:00Z")], doc_text={"pr9": "isi baru"})
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha"})
    assert "Dokumen terbaru" in out and "isi baru" in out and "Mental model" not in out


def test_topic_adds_recall_only_for_the_topic():
    fake = Fake(models=[model()], docs=[doc("pr9", "2026-12-23T09:00:00Z")],
                recall=lambda q: [{"id": q, "text": f"fakta {q}"}])
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha", "topic": "login"})
    assert "Fakta terkait 'login':" in out and "- fakta login" in out
    queries = [json.loads(r.content)["query"] for r in fake.calls if r.url.path.endswith("/recall")]
    assert queries == ["login", "update terakhir login"] or sorted(queries) == sorted(["login", "update terakhir login"])
    assert not any(r.url.path.endswith("/reflect") for r in fake.calls)


def test_empty_bank_falls_back_to_broad_recall():
    fake = Fake(recall=lambda q: [{"id": q, "text": f"lama {q}"}])
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha"})
    assert "Fakta terkait:" in out and "lama terbaru" in out


def test_everything_empty_gives_notice_and_not_an_error():
    _, tools = make(Fake())
    assert run(tools["memory_overview"], {"bank": "app-alpha"}) == NO_OVERVIEW


def test_failing_models_endpoint_does_not_hide_documents():
    fake = Fake(models_status=500, docs=[doc("pr9", "2026-12-23T09:00:00Z")], doc_text={"pr9": "isi"})
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha"})
    assert "Dokumen terbaru" in out and "isi" in out


def test_slow_models_endpoint_times_out_but_documents_return(monkeypatch):
    from app.agent import tools_memory

    monkeypatch.setattr(tools_memory, "OVERVIEW_STEP_TIMEOUT", 0.1)
    fake = Fake(slow_models=True, docs=[doc("pr9", "2026-12-23T09:00:00Z")], doc_text={"pr9": "isi"})
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha"})
    assert "Dokumen terbaru" in out


def test_output_is_bounded():
    big = "x " * 5000
    docs = [doc(f"d{i}", f"2026-12-{i + 1:02d}T09:00:00Z") for i in range(20)]
    fake = Fake(models=[model(content=big, stale=True) for _ in range(5)], docs=docs,
                doc_text={"d0": big, "d1": big})
    _, tools = make(fake)
    out = run(tools["memory_overview"], {"bank": "app-alpha"})
    assert len(out) <= OVERVIEW_MAX_CHARS + 20
    assert out.count("\n- ") <= 8 + 15


def test_invalid_bank_and_down():
    _, tools = make(Fake())
    assert run(tools["memory_overview"], {"bank": "../x"}) == ERR_BANK_INVALID
    _, tools = make(Fake(down=True))
    assert run(tools["memory_overview"], {"bank": "personal"}) == ERR_DOWN


def test_tool_stays_read_only_and_describes_models():
    _, tools = make(Fake())
    t = tools["memory_overview"]
    assert t.risk is Risk.READ
    assert "Mental Model" in t.description and "dokumen terbaru" in t.description
