"""Consecutive-failure circuit breaker with an injectable clock."""
from __future__ import annotations

import time
from collections.abc import Callable


class Breaker:
    """Opens after `threshold` consecutive failures and stays open for `cooldown` seconds.

    After the cooldown one trial call is allowed (half-open); success closes it, failure re-opens it.

    `allow()` checks and restarts the cooldown without awaiting, so on one event loop exactly one of several
    concurrent callers becomes the probe; the others are refused until it finishes or the cooldown passes again."""

    def __init__(self, threshold: int, cooldown: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold, self.cooldown, self.clock = threshold, cooldown, clock
        self._failures = 0
        self._opened_at: float | None = None

    def allow(self) -> bool:
        if self._opened_at is None:
            return True
        if self.clock() - self._opened_at >= self.cooldown:
            self._opened_at = self.clock()  # half-open: let one trial through, then wait again
            return True
        return False

    def success(self) -> None:
        self._failures, self._opened_at = 0, None

    def failure(self) -> None:
        self._failures += 1
        if self._failures >= self.threshold:
            self._opened_at = self.clock()
