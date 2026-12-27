"""OpenAI-compatible provider client with fixed-order fallback and cooldowns.

Logs carry provider names, status codes and exception type names only. Keys,
bodies, messages and full URLs are never logged or put in exception text.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from app.agent.config import AgentConfig, ProviderSpec
from app.agent.limiter import RateLimiter
from app.agent.shrink import is_size_error, shrink_request

log = logging.getLogger(__name__)

MAX_TOKENS = 4096
TEMPERATURE = 0.3
CONNECT_CAP = 10.0
LIMITER_WAIT_CAP = 15.0
DEFAULT_RETRY_AFTER = 60.0
MIN_COOLDOWN = 1.0
MAX_COOLDOWN = 300.0


class AgentUnavailable(Exception):
    """No provider could answer."""


class AgentTimeout(Exception):
    """The deadline passed before a provider answered."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string until validated by the caller


@dataclass(frozen=True)
class LlmReply:
    content: str
    tool_calls: tuple[ToolCall, ...]
    provider: str


class _Malformed(Exception):
    pass


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def _clean_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Shallow copies without a top-level ``name`` key. The input is untouched."""
    out: list[dict[str, Any]] = []
    for m in messages:
        out.append({k: v for k, v in m.items() if k != "name"})
    return out


def _parse_reply(data: Any, provider: str) -> LlmReply:
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise _Malformed() from None
    if not isinstance(msg, dict):
        raise _Malformed()
    content = msg.get("content")
    if content is None:
        content = ""
    elif not isinstance(content, str):
        raise _Malformed()
    raw_calls = msg.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise _Malformed()
    calls: list[ToolCall] = []
    for i, tc in enumerate(raw_calls):
        try:
            fn = tc["function"]
            name = fn["name"]
            args = fn.get("arguments", "")
        except (KeyError, TypeError, AttributeError):
            raise _Malformed() from None
        if not isinstance(name, str) or not name:
            raise _Malformed()
        if args is None:
            args = ""
        elif isinstance(args, (dict, list)):
            args = json.dumps(args)
        elif not isinstance(args, str):
            raise _Malformed()
        call_id = tc.get("id")
        call_id = str(call_id) if call_id not in (None, "") else f"call_{i}"
        calls.append(ToolCall(id=call_id, name=name, arguments=args))
    if not content and not calls:
        raise _Malformed()
    return LlmReply(content=content, tool_calls=tuple(calls), provider=provider)


def _retry_after(resp: httpx.Response) -> float:
    raw = resp.headers.get("retry-after")
    try:
        value = float(raw) if raw is not None else DEFAULT_RETRY_AFTER
    except ValueError:
        value = DEFAULT_RETRY_AFTER
    if value != value:  # NaN
        value = DEFAULT_RETRY_AFTER
    return max(MIN_COOLDOWN, min(MAX_COOLDOWN, value))


class LlmClient:
    def __init__(
        self,
        config: AgentConfig,
        *,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._config = config
        self._clock = clock
        self._sleep = sleep
        self._owns_http = http is None
        self._http = http or httpx.AsyncClient()
        self._limiter = limiter
        self._cooldowns: dict[str, float] = {}

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    def _get_limiter(self) -> RateLimiter:
        if self._limiter is None:
            self._limiter = RateLimiter(
                max(1, self._config.rpm_limit), self._clock, self._sleep
            )
        return self._limiter

    def _on_cooldown(self, name: str) -> bool:
        until = self._cooldowns.get(name)
        if until is None:
            return False
        if self._clock() >= until:
            del self._cooldowns[name]
            return False
        return True

    def _cool(self, name: str, seconds: float) -> None:
        self._cooldowns[name] = self._clock() + seconds

    def _candidates(self, need_vision: bool) -> list[ProviderSpec]:
        out = []
        for p in self._config.usable_providers():
            if need_vision and not p.vision:
                continue
            if self._on_cooldown(p.name):
                continue
            out.append(p)
        return out

    def _body(
        self, spec: ProviderSpec, messages: list[dict], tools: list[dict] | None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": spec.model,
            "messages": _clean_messages(messages),
            "max_tokens": MAX_TOKENS,
            "temperature": TEMPERATURE,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if spec.name == "nim":
            body["chat_template_kwargs"] = {"enable_thinking": self._config.thinking}
        return body

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        need_vision: bool = False,
        deadline: float,
    ) -> LlmReply:
        failures: list[str] = []
        for spec in self._candidates(need_vision):
            left = deadline - self._clock()
            if left <= 0:
                raise AgentTimeout("deadline reached")
            if spec.name == "nim":
                granted = await self._get_limiter().acquire(min(LIMITER_WAIT_CAP, left))
                if not granted:
                    log.warning("provider=%s skipped: rate limit", spec.name)
                    failures.append(f"{spec.name}=rate_limit")
                    continue
                left = deadline - self._clock()
                if left <= 0:
                    raise AgentTimeout("deadline reached")
            reply, why = await self._try(spec, messages, tools, deadline)
            if reply is not None:
                return reply
            failures.append(f"{spec.name}={why}")
        if deadline - self._clock() <= 0 and failures:
            raise AgentTimeout("deadline reached")
        detail = ", ".join(failures) if failures else "no usable provider"
        raise AgentUnavailable(f"all providers failed: {detail}")

    def _timeout(self, spec: ProviderSpec, deadline: float) -> httpx.Timeout | None:
        """Per attempt limit: the provider's read timeout capped by the time left.

        ``read`` is the wait for the (non-streamed) answer. connect, write and pool
        stay short (at most CONNECT_CAP). See httpx timeout docs.
        """
        t = min(spec.timeout, deadline - self._clock())
        if t <= 0:
            return None
        c = min(CONNECT_CAP, t)
        return httpx.Timeout(connect=c, read=t, write=c, pool=c)

    async def _post(
        self, spec: ProviderSpec, body: dict[str, Any], deadline: float
    ) -> tuple[httpx.Response | None, str]:
        timeout = self._timeout(spec, deadline)
        if timeout is None:
            return None, "deadline"
        url = spec.base_url.rstrip("/") + "/chat/completions"
        try:
            resp = await self._http.post(
                url,
                json=body,
                headers={"Authorization": f"Bearer {spec.api_key}"},
                timeout=timeout,
            )
        except Exception as e:  # network, timeout, protocol errors
            name = type(e).__name__
            log.warning("provider=%s host=%s error=%s", spec.name, _host(spec.base_url), name)
            return None, name
        return resp, ""

    async def _try(
        self,
        spec: ProviderSpec,
        messages: list[dict],
        tools: list[dict] | None,
        deadline: float,
    ) -> tuple[LlmReply | None, str]:
        resp, err = await self._post(spec, self._body(spec, messages, tools), deadline)
        if resp is None:
            return None, err
        if spec.name != "nim" and is_size_error(resp.status_code, _peek(resp)):
            # One smaller retry on the same fallback provider. Never for the primary.
            log.warning("provider=%s status=%d retrying smaller", spec.name, resp.status_code)
            small_msgs, small_tools = shrink_request(messages, tools)
            resp, err = await self._post(
                spec, self._body(spec, small_msgs, small_tools), deadline
            )
            if resp is None:
                return None, err
        return self._handle(spec, resp)

    def _handle(self, spec: ProviderSpec, resp: httpx.Response) -> tuple[LlmReply | None, str]:
        status = resp.status_code
        if status == 200:
            try:
                return _parse_reply(resp.json(), spec.name), "ok"
            except (_Malformed, ValueError):
                log.warning("provider=%s malformed reply", spec.name)
                return None, "malformed"
        log.warning("provider=%s status=%d", spec.name, status)
        if status == 429:
            self._cool(spec.name, _retry_after(resp))
        elif status in (401, 403):
            self._cool(spec.name, float(self._config.auth_cooldown_seconds))
        return None, str(status)


def _peek(resp: httpx.Response) -> str:
    """Body text used only to classify the error. Never logged."""
    try:
        return resp.text[:2000] if resp.status_code != 200 else ""
    except Exception:
        return ""
