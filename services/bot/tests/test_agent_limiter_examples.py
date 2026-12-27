import asyncio

from app.agent.limiter import RateLimiter
import pytest


class Fake:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def clock(self):
        return self.t

    async def sleep(self, s):
        self.slept.append(s)
        self.t += s


def run(c):
    return asyncio.run(c)


def test_invalid_rpm():
    with pytest.raises(ValueError):
        RateLimiter(0)


def test_grants_up_to_rpm_then_refuses():
    f = Fake()
    rl = RateLimiter(3, f.clock, f.sleep)

    async def go():
        r = [await rl.acquire(0) for _ in range(4)]
        return r

    assert run(go()) == [True, True, True, False]
    assert f.slept == []


def test_refusal_when_wait_too_long_records_nothing():
    f = Fake()
    rl = RateLimiter(1, f.clock, f.sleep)

    async def go():
        assert await rl.acquire(0)
        f.t += 10
        assert not await rl.acquire(15)  # needs 50s
        assert f.slept == []
        f.t += 50
        return await rl.acquire(0)

    assert run(go())


def test_grant_after_waiting():
    f = Fake()
    rl = RateLimiter(1, f.clock, f.sleep)

    async def go():
        assert await rl.acquire(0)
        f.t += 50
        return await rl.acquire(15)

    assert run(go())
    assert f.slept == [10.0]


def test_concurrency_does_not_over_grant():
    f = Fake()
    rl = RateLimiter(5, f.clock, f.sleep)

    async def go():
        return await asyncio.gather(*[rl.acquire(0) for _ in range(20)])

    res = run(go())
    assert sum(res) == 5
