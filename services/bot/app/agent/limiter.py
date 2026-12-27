"""Sliding-window rate limiter (60 seconds) with injectable clock and sleep."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Awaitable, Callable

WINDOW_SECONDS = 60.0


class RateLimiter:
    def __init__(
        self,
        rpm: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rpm < 1:
            raise ValueError("rpm must be >= 1")
        self._rpm = rpm
        self._clock = clock
        self._sleep = sleep
        self._grants: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self, max_wait: float) -> bool:
        """Take a slot, waiting at most ``max_wait`` seconds. False if not possible."""
        deadline = self._clock() + max(0.0, max_wait)
        while True:
            async with self._lock:
                now = self._clock()
                while self._grants and now - self._grants[0] >= WINDOW_SECONDS:
                    self._grants.popleft()
                if len(self._grants) < self._rpm:
                    self._grants.append(now)
                    return True
                wait = self._grants[0] + WINDOW_SECONDS - now
                if wait > deadline - now:
                    return False
            # Lock released while sleeping; state is re-checked on retry.
            await self._sleep(wait)
