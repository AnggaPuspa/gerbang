"""In-memory sliding-window limiter keyed by principal and bucket, with an injectable clock."""
from __future__ import annotations

import math
import time
from collections import defaultdict, deque
from collections.abc import Callable

MAX_KEYS = 5000


class BucketLimiter:
    def __init__(self, limits: dict[str, int], window: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limits, self.window, self.clock = limits, window, clock
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(self, principal: str, bucket: str) -> int | None:
        """Record a call. Returns None when allowed, else the seconds until a slot frees up."""
        now = self.clock()
        hits = self._hits[(principal, bucket)]
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.limits[bucket]:
            return max(1, math.ceil(hits[0] + self.window - now))
        hits.append(now)
        if len(self._hits) > MAX_KEYS:
            self._prune(now)
        return None

    def _prune(self, now: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= now - self.window]:
            del self._hits[key]
        if len(self._hits) > MAX_KEYS:  # still full of active keys: drop the oldest half
            for key in sorted(self._hits, key=lambda k: self._hits[k][-1])[: MAX_KEYS // 2]:
                del self._hits[key]
