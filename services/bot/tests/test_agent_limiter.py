"""Property test for the rate limiter (personal-agent)."""
from __future__ import annotations

import asyncio

from hypothesis import given, settings, strategies as st

from app.agent.limiter import RateLimiter

WINDOW = 60.0


# Feature: personal-agent, Property 6: Rate limiter
# **Validates: Requirements 4.9**
@settings(max_examples=200, deadline=None)
@given(
    rpm=st.integers(1, 40),
    steps=st.lists(
        st.tuples(st.integers(0, 240), st.integers(0, 240)),  # half-seconds
        min_size=1,
        max_size=120,
    ),
)
def test_rate_limiter_never_exceeds_rpm(rpm, steps):
    now = [1000.0]

    def clock() -> float:
        return now[0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    async def run() -> None:
        limiter = RateLimiter(rpm, clock=clock, sleep=sleep)
        grants: list[float] = []
        for adv, wait in steps:
            now[0] += adv / 2
            max_wait = wait / 2
            t0 = now[0]
            active = [g for g in grants if t0 - g < WINDOW]
            needed = 0.0 if len(active) < rpm else active[0] + WINDOW - t0
            before = list(grants)
            ok = await limiter.acquire(max_wait)
            if ok:
                grants.append(now[0])
            else:
                assert grants == before  # a refusal records no grant
            if max_wait >= needed:
                assert ok, "acquire with enough max_wait must be granted"
            else:
                assert not ok
            assert now[0] - t0 <= max_wait + 1e-9
        for g in grants:
            in_window = [x for x in grants if g <= x < g + WINDOW]
            assert len(in_window) <= rpm

    asyncio.run(run())
