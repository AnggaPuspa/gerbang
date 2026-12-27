"""Provider chain: skipping, cooldowns, one attempt, no sleeping, no content in logs."""
from __future__ import annotations

import asyncio
import logging

import pytest

from app.media.chain import ProviderCooldowns, ProviderFailed, run_chain
from tests.upload_helpers import arun


class Fake:
    def __init__(self, result="ok", exc=None, configured=True):
        self.result, self.exc, self.configured, self.calls = result, exc, configured, 0

    async def read(self):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.result


async def call(p):
    return await p.read()


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


@arun
async def test_first_success_wins_and_later_not_called():
    a, b = Fake("A"), Fake("B")
    assert await run_chain(("a", "b"), {"a": a, "b": b}, call, ProviderCooldowns(), "foto") == "A"
    assert b.calls == 0


@arun
@pytest.mark.parametrize("exc", [ProviderFailed(413), ProviderFailed(500), ProviderFailed(None),
                                 asyncio.TimeoutError(), ConnectionError("x"), None])
async def test_failures_fall_through(exc):
    a = Fake("" if exc is None else "x", exc)
    b = Fake("B")
    assert await run_chain(("a", "b"), {"a": a, "b": b}, call, ProviderCooldowns(), "foto") == "B"
    assert a.calls == 1


@arun
async def test_all_fail_returns_none_one_attempt_each():
    a, b = Fake(exc=ProviderFailed(500)), Fake(exc=ProviderFailed(500))
    assert await run_chain(("a", "b"), {"a": a, "b": b}, call, ProviderCooldowns(), "foto") is None
    assert (a.calls, b.calls) == (1, 1)


@arun
async def test_unconfigured_and_missing_skipped():
    a = Fake(configured=False)
    b = Fake("B")
    r = await run_chain(("a", "zzz", "b"), {"a": a, "b": b}, call, ProviderCooldowns(), "foto")
    assert r == "B" and a.calls == 0


@arun
@pytest.mark.parametrize("status", [401, 402, 403])
async def test_auth_status_sets_cooldown(status):
    clock = Clock()
    cd = ProviderCooldowns(clock)
    a, b = Fake(exc=ProviderFailed(status)), Fake("B")
    await run_chain(("a", "b"), {"a": a, "b": b}, call, cd, "foto")
    await run_chain(("a", "b"), {"a": a, "b": b}, call, cd, "foto")
    assert a.calls == 1 and cd.active("a")
    clock.t = 901
    assert not cd.active("a")


@arun
async def test_429_cooldown_from_retry_after_without_sleep(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("must not sleep")

    monkeypatch.setattr(asyncio, "sleep", boom)
    clock = Clock()
    cd = ProviderCooldowns(clock)
    a, b = Fake(exc=ProviderFailed(429, 7)), Fake("B")
    assert await run_chain(("a", "b"), {"a": a, "b": b}, call, cd, "foto") == "B"
    clock.t = 6
    assert cd.active("a")
    clock.t = 8
    assert not cd.active("a")


@arun
async def test_429_default_and_cap():
    clock = Clock()
    cd = ProviderCooldowns(clock)
    await run_chain(("a",), {"a": Fake(exc=ProviderFailed(429))}, call, cd, "foto")
    clock.t = 59
    assert cd.active("a")
    clock.t = 61
    assert not cd.active("a")
    clock.t = 0
    await run_chain(("a",), {"a": Fake(exc=ProviderFailed(429, 9999))}, call, cd, "foto")
    clock.t = 119
    assert cd.active("a")
    clock.t = 121
    assert not cd.active("a")


@arun
async def test_logs_have_no_content(caplog):
    caplog.set_level(logging.DEBUG)
    a = Fake(exc=RuntimeError("secret-caption-text"))
    b = Fake("hasil-rahasia-isi")
    await run_chain(("a", "b"), {"a": a, "b": b}, call, ProviderCooldowns(), "foto")
    text = caplog.text
    assert "secret-caption-text" not in text and "hasil-rahasia-isi" not in text
    assert "provider=a" in text and "kind=foto" in text and "RuntimeError" in text
