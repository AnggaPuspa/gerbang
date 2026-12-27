"""Unit tests for the read-only Hindsight client, discovery and 404 isolation."""

from __future__ import annotations

import httpx
import pytest

from app.memory.hindsight import BankNotAllowed, HindsightReader

BASE = "http://hindsight.test"


def make_reader(read_banks, calls, *, auto_discover=False, handler=None, clock=None, ttl=300.0):
    def default_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path.endswith("/banks") or path.endswith("/banks/"):
            return httpx.Response(
                200,
                json={
                    "banks": [
                        {"bank_id": "personal"},
                        {"bank_id": "courses"},
                        {"bank_id": "app-alpha"},
                    ],
                    "total": 3,
                    "limit": 100,
                    "offset": 0,
                },
            )
        if path.endswith("/memories/recall"):
            if "/banks/notes/" in path:
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "1",
                            "text": "a",
                            "scores": {"final": 0.91},
                        }
                    ]
                },
            )
        if path.endswith("/memories/list"):
            return httpx.Response(200, json={"items": [{"id": "2", "text": "b"}]})
        if path.endswith("/operations"):
            return httpx.Response(
                200, json={"operations": [{"id": "3", "status": "failed"}]}
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler or default_handler))
    kwargs = {"client": client, "auto_discover": auto_discover, "bank_cache_ttl": ttl}
    if clock is not None:
        kwargs["clock"] = clock
    return HindsightReader(BASE, "key", read_banks, **kwargs)


async def _call_all(reader, bank):
    await reader.recall(bank, "q")
    await reader.list_memories(bank, 10, 0)
    await reader.operations(bank)


@pytest.mark.asyncio
async def test_personal_can_be_read_when_allowed():
    calls: list[httpx.Request] = []
    reader = make_reader(["personal", "work"], calls)
    facts = await reader.recall("personal", "siapa saya")
    assert [f.id for f in facts] == ["1"]
    assert facts[0].score == 0.91
    assert calls and "/banks/personal/" in calls[0].url.path


@pytest.mark.asyncio
async def test_auto_discover_allows_personal_and_project_banks():
    calls: list[httpx.Request] = []
    reader = make_reader([], calls, auto_discover=True)
    assert [f.id for f in await reader.recall("personal", "q")] == ["1"]
    assert [f.id for f in await reader.recall("app-alpha", "q")] == ["1"]


@pytest.mark.asyncio
async def test_unknown_bank_refused_without_http_call():
    calls: list[httpx.Request] = []
    reader = make_reader(["work"], calls)
    with pytest.raises(BankNotAllowed):
        await _call_all(reader, "other")
    assert calls == []


@pytest.mark.asyncio
async def test_allowed_bank_works():
    calls: list[httpx.Request] = []
    reader = make_reader(["work", "learning"], calls)
    facts = await reader.recall("work", "q")
    assert [f.id for f in facts] == ["1"]
    assert [f.id for f in await reader.list_memories("learning", 10, 0)] == ["2"]
    assert [o.status for o in await reader.operations("work", status="failed")] == [
        "failed"
    ]
    assert len(calls) == 3
    assert all(c.headers["Authorization"] == "Bearer key" for c in calls)
    assert all("/banks/work/" in c.url.path or "/banks/learning/" in c.url.path for c in calls)


@pytest.mark.asyncio
async def test_missing_bank_recall_returns_empty():
    calls: list[httpx.Request] = []
    reader = make_reader(["notes", "courses"], calls)
    assert await reader.recall("notes", "q") == []
    assert [f.id for f in await reader.recall("courses", "q")] == ["1"]


@pytest.mark.asyncio
async def test_discover_banks_and_ttl_cache():
    calls: list[httpx.Request] = []

    class Clock:
        def __init__(self) -> None:
            self.now = 1000.0

        def __call__(self) -> float:
            return self.now

    clock = Clock()
    reader = make_reader([], calls, auto_discover=True, clock=clock, ttl=300.0)
    first = await reader.discover_banks()
    second = await reader.discover_banks()
    assert first == ("personal", "courses", "app-alpha")
    assert second == first
    list_calls = [c for c in calls if c.url.path.endswith("/banks")]
    assert len(list_calls) == 1
    clock.now += 301
    await reader.discover_banks()
    list_calls = [c for c in calls if c.url.path.endswith("/banks")]
    assert len(list_calls) == 2


@pytest.mark.asyncio
async def test_discover_failure_uses_fallback():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503)

    reader = make_reader(["courses"], calls, auto_discover=False, handler=handler)
    banks = await reader.discover_banks()
    assert "personal" in banks
    assert "courses" in banks


@pytest.mark.asyncio
async def test_explicit_allowlist_filters_discovered_banks():
    calls: list[httpx.Request] = []
    reader = make_reader(["courses"], calls, auto_discover=False)
    banks = await reader.discover_banks()
    assert "courses" in banks
    assert "personal" in banks  # profile bank stays in scope
    assert "app-alpha" not in banks


@pytest.mark.asyncio
async def test_only_read_requests_are_issued():
    calls: list[httpx.Request] = []
    reader = make_reader(["work"], calls)
    await _call_all(reader, "work")
    await reader.health()
    await reader.discover_banks()
    for c in calls:
        assert c.method in {"GET", "POST"}
        if c.method == "POST":
            assert c.url.path.endswith("/memories/recall")
    assert not any(c.method in {"PUT", "PATCH", "DELETE"} for c in calls)


def test_no_mutating_methods_exist():
    public = {n for n in dir(HindsightReader) if not n.startswith("_")}
    assert public == {
        "from_settings",
        "discovery_degraded",
        "aclose",
        "assert_bank_allowed",
        "health",
        "recall",
        "reflect",
        "list_memories",
        "cached_banks",
        "mental_models",
        "recent_documents",
        "document_text",
        "operations",
        "discover_banks",
        "fallback_banks",
        "auto_discover",
    }
    banned = ("retain", "delete", "update", "retry", "create", "put", "write", "remove")
    assert not [n for n in public if any(b in n.lower() for b in banned)]
