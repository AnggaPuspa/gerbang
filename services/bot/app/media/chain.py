"""Provider chain with cooldowns. One attempt per provider per media, no sleeping."""
from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable, Mapping

logger = logging.getLogger(__name__)

AUTH_COOLDOWN_SECONDS = 900.0
RATE_COOLDOWN_DEFAULT = 60.0
RATE_COOLDOWN_CAP = 120.0
_AUTH_STATUSES = frozenset({401, 402, 403})


class ProviderFailed(Exception):
    """A provider attempt failed. Carries only the HTTP status and Retry-After."""

    def __init__(self, status: int | None = None, retry_after: float | None = None) -> None:
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"provider failed (status={status})")


class ProviderCooldowns:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: dict[str, float] = {}

    def set(self, name: str, seconds: float) -> None:
        self._until[name] = self._clock() + max(0.0, seconds)

    def active(self, name: str) -> bool:
        until = self._until.get(name)
        if until is None:
            return False
        if self._clock() >= until:
            del self._until[name]
            return False
        return True


def _apply_cooldown(name: str, exc: ProviderFailed, cooldowns: ProviderCooldowns) -> None:
    if exc.status in _AUTH_STATUSES:
        cooldowns.set(name, AUTH_COOLDOWN_SECONDS)
    elif exc.status == 429:
        wait = exc.retry_after if exc.retry_after is not None else RATE_COOLDOWN_DEFAULT
        cooldowns.set(name, min(max(wait, 0.0), RATE_COOLDOWN_CAP))


def _usable(name: str, provider: Any, cooldowns: ProviderCooldowns) -> bool:
    if provider is None or not getattr(provider, "configured", False):
        return False
    return not cooldowns.active(name)


async def _attempt(
    name: str, provider: Any, call: Callable[[Any], Awaitable[str]],
    cooldowns: ProviderCooldowns, kind: str,
) -> str | None:
    start = time.monotonic()
    status: int | None = None
    result: str | None = None
    try:
        result = (await call(provider) or "").strip() or None
    except ProviderFailed as exc:
        status = exc.status
        _apply_cooldown(name, exc, cooldowns)
    except Exception as exc:  # timeout, network, parse: move on, log the type only
        logger.warning("media provider=%s kind=%s error=%s", name, kind, type(exc).__name__)
    ms = int((time.monotonic() - start) * 1000)
    logger.info(
        "media provider=%s kind=%s status=%s ok=%s ms=%d",
        name, kind, status if status is not None else "-", result is not None, ms,
    )
    return result


async def run_chain(
    names: tuple[str, ...],
    providers: Mapping[str, Any],
    call: Callable[[Any], Awaitable[str]],
    cooldowns: ProviderCooldowns,
    kind: str,
) -> str | None:
    """First non-empty answer in chain order, or None. Max one attempt per provider."""
    for name in names:
        provider = providers.get(name)
        if not _usable(name, provider, cooldowns):
            continue
        result = await _attempt(name, provider, call, cooldowns, kind)
        if result is not None:
            return result
    return None
