"""Document extraction runs in worker threads: responsive loop, timeout message, bounded slots."""
from __future__ import annotations

from app.i18n import t

import asyncio
import threading
import time
from typing import Any

import httpx
import pytest
from mcp import Client

from app.lms_live import tools_common
from app.lms_live.client import LiveClient
from app.lms_live.tools_common import (
    ExtractTimeout,
    LiveContext,
    extract_text,
)
from tests.test_lms_live_tools import BASE, WSTOKEN, Moodle, build, call, settings_for


pytestmark = pytest.mark.anyio


def make_ctx(**over: Any) -> LiveContext:
    client = LiveClient(BASE, WSTOKEN, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    return LiveContext(client=client, base_url=BASE, **over)


@pytest.fixture
def moodle() -> Moodle:
    return Moodle()


class Blocker:
    """Fake extractor that blocks on an Event and tracks parallelism."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.finished = 0

    def __call__(self, data: bytes, name: str, max_chars: int) -> str:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            self.release.wait(5)
            return "teks hasil"
        finally:
            with self.lock:
                self.active -= 1
                self.finished += 1


@pytest.fixture
def blocker(monkeypatch: pytest.MonkeyPatch):
    b = Blocker()
    monkeypatch.setattr(tools_common, "extract_bytes", b)
    yield b
    b.release.set()


async def test_event_loop_stays_responsive_during_extraction(blocker: Blocker) -> None:
    ctx = make_ctx(extract_timeout=5)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    task = asyncio.create_task(ticker())
    job = asyncio.create_task(extract_text(ctx, b"x", "a.pdf", 10))
    await asyncio.sleep(0.2)
    assert not job.done()
    assert ticks >= 5  # the loop kept running while the extractor was blocked
    blocker.release.set()
    assert await job == "teks hasil"
    task.cancel()


async def test_timeout_raises_and_slot_is_held_until_thread_ends(blocker: Blocker) -> None:
    ctx = make_ctx(extract_timeout=0.1, extract_concurrency=1)
    start = time.monotonic()
    with pytest.raises(ExtractTimeout):
        await extract_text(ctx, b"x", "a.pdf", 10)
    assert time.monotonic() - start < 1
    # the abandoned thread still occupies the only slot, so the next job cannot start
    with pytest.raises(ExtractTimeout):
        await extract_text(ctx, b"y", "b.pdf", 10)
    assert blocker.peak == 1
    blocker.release.set()
    for _ in range(100):
        if blocker.finished:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)
    assert await extract_text(ctx, b"z", "c.pdf", 10) == "teks hasil"


async def test_concurrency_is_bounded(blocker: Blocker) -> None:
    ctx = make_ctx(extract_timeout=5, extract_concurrency=2)
    jobs = [asyncio.create_task(extract_text(ctx, b"x", f"{i}.pdf", 10)) for i in range(5)]
    await asyncio.sleep(0.2)
    assert blocker.peak == 2
    blocker.release.set()
    assert await asyncio.gather(*jobs) == ["teks hasil"] * 5
    assert blocker.peak == 2


async def test_thread_drops_input_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []

    def fake(data: bytes, name: str, max_chars: int) -> str:
        seen.append(len(data))
        return "ok"

    monkeypatch.setattr(tools_common, "extract_bytes", fake)
    ctx = make_ctx()
    assert await extract_text(ctx, b"abc", "a.txt", 10) == "ok"
    assert seen == [3]


async def test_tool_returns_friendly_message_on_stuck_extraction(
    settings, drive, ingest, moodle: Moodle, blocker: Blocker
) -> None:
    server, _ = build(settings_for(settings, lms_live_timeout_seconds=0.3), drive, ingest, moodle)
    async with Client(server) as c:
        start = time.monotonic()
        out = await call(c, "lms_baca_materi", query="slide lama")
        assert time.monotonic() - start < 3
        blocker.release.set()
    assert out["status"] == "unreadable"
    assert out["message"] == t("lms.extract_timeout")
    assert "tepat waktu" in out["message"]


async def test_assignment_attachment_timeout_note(
    settings, drive, ingest, moodle: Moodle, blocker: Blocker
) -> None:
    server, _ = build(settings_for(settings, lms_live_timeout_seconds=0.3), drive, ingest, moodle)
    async with Client(server) as c:
        out = await call(c, "lms_tugas_detail", query="proposal", lampiran="1")
        blocker.release.set()
    notes = [a.get("catatan", "") for a in out["lampiran"]]
    assert any("tepat waktu" in n for n in notes)
    assert "instruksi" in out
