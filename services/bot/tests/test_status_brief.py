"""Unit tests for /status and morning brief formatting (Req 11.1, 12.2, 12.3)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from app import texts
from app.ai.openrouter import RouterStatus
from app.monitor.bridge import BridgeReport, FileProblem
from app.monitor.brief import (
    MAX_LINES,
    RepoPRs,
    fetch_open_prs,
    format_brief,
)
from app.monitor.health import CheckResult
from app.monitor.status import StatusData, format_status
from app.store import DayCounts

LOCAL_TZ = ZoneInfo("Asia/Makassar")
NOW = datetime(2025, 3, 5, 7, 30, tzinfo=LOCAL_TZ)
TOKEN = "ghp_SECRETTOKEN1234567890"


def _bridge() -> BridgeReport:
    return BridgeReport(
        counts={
            "courses": {"pending": 1, "error": 2},
            "notes": {"pending": 4, "error": 0, "synced": 9},
        },
        stuck=(FileProblem("a.md", "notes", since=1.0),),
    )


def _router() -> RouterStatus:
    return RouterStatus(True, ("m1",), 3, 2, "m1", 1.0)


def test_format_status_all_sources_ok():
    out = format_status(
        StatusData(
            now=NOW,
            captures=DayCounts(5, 1),
            hindsight=CheckResult("hindsight", True),
            drive=CheckResult("drive_mcp", True),
            bridge=_bridge(),
            router=_router(),
        )
    )
    assert "tidak terbaca" not in out
    assert "Catatan hari ini: 5 (dihapus: 1)" in out
    assert "Hindsight: ✅ OK" in out and "Drive-MCP: ✅ OK" in out
    assert "Ingest notes: pending 4 · macet 1 · gagal 0" in out
    assert "Ingest courses: pending 1 · macet 0 · gagal 2" in out
    assert "OpenRouter: 2/3 key sehat · terakhir m1" in out
    assert "5 Maret 2025, 07:30" in out or "Mar" in out


def test_format_status_unreadable_sources_marked_independently():
    out = format_status(
        StatusData(
            now=NOW,
            captures=None,
            hindsight=None,
            drive=CheckResult("drive_mcp", False),
            bridge=BridgeReport(error="boom"),
            router=None,
        )
    )
    assert "Catatan hari ini: tidak terbaca" in out
    assert "Hindsight: tidak terbaca" in out
    assert "Drive-MCP: ❌ bermasalah" in out  # failed source still reported
    assert "Ingest notes: tidak terbaca" in out
    assert "Ingest courses: tidak terbaca" in out
    assert "OpenRouter: tidak terbaca" in out
    assert "boom" not in out


def test_format_status_openrouter_not_configured_and_no_model():
    base = dict(now=NOW, captures=DayCounts(0, 0))
    out = format_status(
        StatusData(**base, router=RouterStatus(False, (), 0, 0, None, None))
    )
    assert texts.STATUS_OPENROUTER_NOT_CONFIGURED in out
    out = format_status(
        StatusData(**base, router=RouterStatus(True, ("m",), 1, 1, None, None))
    )
    assert f"terakhir {texts.STATUS_NO_MODEL_YET}" in out


def test_brief_basic_and_ingest_warning():
    out = format_brief(NOW, DayCounts(2, 0), DayCounts(7, 1), _bridge(), None)
    assert "kemarin 7 · hari ini 2" in out
    assert "pending 5 · gagal 2 · macet 1" in out
    assert len(out.splitlines()) <= MAX_LINES


def test_brief_healthy_bridge_has_no_warning_and_unreadable_sections():
    healthy = BridgeReport(counts={"notes": {"synced": 3}})
    out = format_brief(NOW, DayCounts(0, 0), DayCounts(0, 0), healthy)
    assert "Ingest" not in out
    out = format_brief(NOW, None, None, BridgeReport(error="x"))
    assert texts.BRIEF_CAPTURES_UNREADABLE in out
    assert "pending ?" in out


def test_brief_line_cap_with_many_repos():
    github = [
        RepoPRs(f"o/r{i}", tuple((n, f"title {n} " + "x" * 100) for n in range(5)))
        for i in range(10)
    ]
    out = format_brief(NOW, DayCounts(1, 0), DayCounts(1, 0), _bridge(), github)
    assert len(out.splitlines()) <= MAX_LINES


def test_brief_github_unavailable_and_pr_summary():
    github = [
        RepoPRs("o/a", ((1, "one"), (2, "two"), (3, "three"))),
        RepoPRs("o/b", None),
    ]
    out = format_brief(NOW, DayCounts(1, 0), DayCounts(1, 0), None, github)
    assert "• o/a: 3" in out
    assert "#1 one" in out and "#2 two" in out and "#3" not in out
    assert "… dan 1 lagi" in out
    assert "• o/b: GitHub tidak tersedia" in out


def test_fetch_open_prs_success_sends_token_only_in_header():
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[{"number": 7, "title": "Fix"}])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await fetch_open_prs(TOKEN, ("o/a",), c)

    res = asyncio.run(run())
    assert res == [RepoPRs("o/a", ((7, "Fix"),))]
    assert seen[0].method == "GET"
    assert TOKEN not in str(seen[0].url)
    out = format_brief(NOW, DayCounts(0, 0), DayCounts(0, 0), None, res)
    assert TOKEN not in out


def test_fetch_open_prs_failure_marks_unavailable_without_leaking_token(caplog):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/bad/pulls"):
            raise httpx.ConnectError(f"cannot connect with {TOKEN}")
        return httpx.Response(403, json={"message": f"nope {TOKEN}"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await fetch_open_prs(TOKEN, ("o/bad", "o/forbidden"), c)

    with caplog.at_level(logging.DEBUG):
        res = asyncio.run(run())
    assert [r.prs for r in res] == [None, None]
    out = format_brief(NOW, DayCounts(0, 0), DayCounts(0, 0), None, res)
    assert out.count("GitHub tidak tersedia") == 2
    assert TOKEN not in out
    assert TOKEN not in caplog.text


def test_fetch_open_prs_skipped_without_token_or_repos():
    assert asyncio.run(fetch_open_prs("", ("o/a",))) == []
    assert asyncio.run(fetch_open_prs(TOKEN, ())) == []
