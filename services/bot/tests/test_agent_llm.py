"""Property tests for app/agent/llm.py (httpx.MockTransport, fake clock, no network)."""
from __future__ import annotations

import asyncio
import copy
import json
import logging

import httpx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.agent.config import AgentConfig, ProviderSpec
from app.agent.llm import AgentUnavailable, LlmClient
from tests.test_agent_llm_examples import HOSTS, Clock, ok

NAMES = ("nim", "gemini", "groq")
PROP = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"
TEXT = st.text(alphabet="abc xyz.,?\n-", min_size=1, max_size=20)
AUTH_COOLDOWN = 900


# ------------------------------------------------------------------ harness
class Rig:
    """Scripted providers behind a MockTransport, a fake clock and sleep."""

    def __init__(self, scripts, keys=None, vision=(True, True, False)):
        self.keys = keys or {n: f"sk-{n}-SECRET" for n in NAMES}
        specs = tuple(
            ProviderSpec(n, f"https://{HOSTS[n]}/v1", self.keys[n], f"{n}-model", v)
            for n, v in zip(NAMES, vision)
        )
        self.config = AgentConfig(provider_specs=specs, auth_cooldown_seconds=AUTH_COOLDOWN)
        self.scripts = {n: list(s) for n, s in scripts.items()}
        self.clock = Clock()
        self.requests: list[tuple[str, dict]] = []

        async def sleep(s: float) -> None:
            self.clock.t += s

        def handler(req: httpx.Request) -> httpx.Response:
            name = next(k for k, v in HOSTS.items() if v == req.url.host)
            self.requests.append((name, json.loads(req.content)))
            script = self.scripts.get(name) or [("ok", "default")]
            outcome = script.pop(0) if len(script) > 1 else script[0]
            return self._respond(name, outcome)

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.client = LlmClient(self.config, http=self.http, clock=self.clock, sleep=sleep)

    def _respond(self, name: str, outcome) -> httpx.Response:
        kind = outcome[0]
        if kind == "ok":
            return ok(outcome[1])
        if kind == "timeout":
            raise httpx.ReadTimeout(f"timed out with {self.keys[name]}")
        if kind == "429":
            headers = {} if outcome[1] is None else {"retry-after": outcome[1]}
            return httpx.Response(429, headers=headers, text=self.keys[name])
        if kind == "5xx":
            return httpx.Response(outcome[1], text=self.keys[name])
        if kind in ("401", "400", "202", "403", "408", "422"):
            return httpx.Response(int(kind), text=self.keys[name])
        if kind == "empty":
            return ok("")
        if kind == "malformed":
            return httpx.Response(200, text="not json " + self.keys[name])
        if kind == "badshape":
            return httpx.Response(200, json={"choices": []})
        raise AssertionError(kind)

    async def complete(self, messages=None, **kw):
        kw.setdefault("deadline", self.clock.t + 1000)
        return await self.client.complete(
            messages or [{"role": "user", "content": "hi"}], None, **kw
        )

    def names_requested(self, start: int = 0) -> list[str]:
        return [n for n, _ in self.requests[start:]]


def clamp_retry(raw):
    """Independent model of the stated cooldown: default 60, clamped to 1..300."""
    value = 60.0
    if raw is not None:
        try:
            value = float(raw)
        except ValueError:
            value = 60.0
        if value != value:
            value = 60.0
    return max(1.0, min(300.0, value))


# --------------------------------------------------------------- strategies
retry_after = st.one_of(
    st.none(),
    st.integers(-50, 1000).map(str),
    st.floats(0, 500, allow_nan=False).map(lambda f: format(f, ".2f")),
    st.sampled_from(["abc", "nan", "inf", "-inf", "1e3", "0"]),
)
failure = st.one_of(
    st.just(("timeout",)),
    st.builds(lambda ra: ("429", ra), retry_after),
    st.builds(lambda c: ("5xx", c), st.integers(500, 599)),
    st.sampled_from([("401",), ("403",), ("400",), ("422",), ("408",), ("202",),
                     ("empty",), ("malformed",), ("badshape",)]),
)
outcome = st.one_of(failure, st.builds(lambda t: ("ok", t), TEXT))
provider_scripts = st.fixed_dictionaries({n: st.lists(outcome, min_size=1, max_size=1) for n in NAMES})


# ------------------------------------------------------------------ Property 4
# Feature: personal-agent, Property 4: Provider fallback is correct
# **Validates: Requirements 4.3, 4.4, 4.5, 4.6, 4.7**
@PROP
@given(scripts=provider_scripts)
def test_property_4_provider_fallback_is_correct(scripts):
    rig = Rig(scripts)
    t0 = rig.clock.t

    async def scenario():
        try:
            # Phase 1: fixed order, first success wins, each provider asked once.
            first_ok = next((n for n in NAMES if scripts[n][0][0] == "ok"), None)
            reached = NAMES if first_ok is None else NAMES[: NAMES.index(first_ok) + 1]
            if first_ok is None:
                try:
                    await rig.complete()
                except AgentUnavailable as exc:
                    text = repr(exc) + str(exc) + repr(exc.args)
                    assert not any(k in text for k in rig.keys.values())
                else:
                    raise AssertionError("expected AgentUnavailable")
            else:
                reply = await rig.complete()
                assert reply.provider == first_ok
                assert reply.content == scripts[first_ok][0][1]
            assert rig.names_requested() == list(reached)

            # Expected cooldowns from the requests that were made.
            until: dict[str, float] = {}
            for n in reached:
                kind = scripts[n][0]
                if kind[0] == "429":
                    until[n] = t0 + clamp_retry(kind[1])
                elif kind[0] in ("401", "403"):
                    until[n] = t0 + AUTH_COOLDOWN
            # Later providers never reached carry no cooldown.
            assert all(n in reached for n in until)

            # Phase 2: replay at times around each expiry; everything now answers ok.
            for n in NAMES:
                rig.scripts[n] = [("ok", f"again-{n}")]
            times = {t0}
            for u in until.values():
                times.update({u - 0.5, u})
            for now in sorted(times):
                rig.clock.t = now
                mark = len(rig.requests)
                on_cd = {n for n, u in until.items() if now < u}
                expected = next((n for n in NAMES if n not in on_cd), None)
                if expected is None:
                    try:
                        await rig.complete()
                    except AgentUnavailable:
                        pass
                    else:
                        raise AssertionError("expected AgentUnavailable")
                    assert rig.requests[mark:] == []
                else:
                    reply = await rig.complete()
                    assert reply.provider == expected
                    # Cooled-down providers are skipped without any request.
                    assert rig.names_requested(mark) == [expected]
        finally:
            await rig.http.aclose()

    asyncio.run(scenario())


# ------------------------------------------------------------------ Property 5
# Feature: personal-agent, Property 5: Vision routing
# **Validates: Requirements 4.10, 13.2**
@PROP
@given(
    scripts=provider_scripts,
    vision=st.tuples(st.booleans(), st.booleans(), st.booleans()),
)
def test_property_5_vision_routing(scripts, vision):
    rig = Rig(scripts, vision=vision)
    capable = [n for n, v in zip(NAMES, vision) if v]

    async def scenario():
        try:
            expected = next((n for n in capable if scripts[n][0][0] == "ok"), None)
            msgs = [{"role": "user", "content": [
                {"type": "text", "text": "apa ini"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ]}]
            if expected is None:
                try:
                    await rig.complete(msgs, need_vision=True)
                except AgentUnavailable:
                    pass
                else:
                    raise AssertionError("expected AgentUnavailable")
            else:
                reply = await rig.complete(msgs, need_vision=True)
                assert reply.provider == expected
            assert set(rig.names_requested()) <= set(capable)
        finally:
            await rig.http.aclose()

    asyncio.run(scenario())


# ------------------------------------------------------------------ Property 7
tool_call = st.builds(
    lambda i, n, a: {"id": f"call_{i}", "type": "function",
                     "function": {"name": n, "arguments": a}},
    st.integers(0, 9),
    st.text(alphabet="abcdefg_", min_size=1, max_size=8),
    st.just("{}"),
)


@st.composite
def message(draw):
    role = draw(st.sampled_from(["system", "user", "assistant", "tool"]))
    m: dict = {"role": role, "content": draw(TEXT)}
    if draw(st.booleans()):
        m["name"] = draw(st.text(alphabet="abcxyz_", min_size=1, max_size=6))
    if role == "tool":
        m["tool_call_id"] = f"call_{draw(st.integers(0, 9))}"
    if role == "assistant" and draw(st.booleans()):
        m["content"] = None
        m["tool_calls"] = draw(st.lists(tool_call, min_size=1, max_size=3))
    return m


# Feature: personal-agent, Property 7: No message carries name, and secrets never leak
# **Validates: Requirements 3.6, 4.12, 15.1**
@PROP
@given(messages=st.lists(message(), min_size=1, max_size=8), need_tools=st.booleans())
def test_property_7_no_name_in_messages(messages, need_tools):
    rig = Rig({n: [("ok", "fine")] for n in NAMES})
    original = copy.deepcopy(messages)
    tools = [{"type": "function", "function": {"name": "memory_recall", "parameters": {}}}]

    async def scenario():
        try:
            await rig.client.complete(
                messages, tools if need_tools else None, deadline=rig.clock.t + 1000
            )
        finally:
            await rig.http.aclose()

    asyncio.run(scenario())
    assert messages == original  # caller's list and dicts not mutated
    assert len(rig.requests) == 1
    sent = rig.requests[0][1]["messages"]
    assert len(sent) == len(original)
    for src, got in zip(original, sent):
        assert "name" not in got
        assert got == {k: v for k, v in src.items() if k != "name"}
        for tc in got.get("tool_calls") or []:
            assert tc["function"]["name"]  # function name stays


key_text = st.text(alphabet=ALNUM, min_size=8, max_size=24).map(lambda s: "sk-" + s)
distinct_keys = st.lists(key_text, min_size=3, max_size=3, unique=True)


# Feature: personal-agent, Property 7: No message carries name, and secrets never leak
# **Validates: Requirements 3.6, 4.12, 15.1**
@PROP
@given(
    keys=distinct_keys,
    scripts=provider_scripts,
    extra=st.sampled_from(["", "again"]),
)
def test_property_7_keys_never_leak(caplog, keys, scripts, extra):
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    rig = Rig(scripts, keys=dict(zip(NAMES, keys)))
    leaked_sources: list[str] = []

    async def scenario():
        try:
            for _ in range(2 if extra else 1):
                try:
                    reply = await rig.complete()
                    assert reply.content
                except Exception as exc:  # noqa: BLE001
                    leaked_sources.append(
                        f"{exc!s}|{exc!r}|{exc.args!r}|{exc.__cause__!r}|{exc.__context__!r}"
                    )
        finally:
            await rig.http.aclose()

    asyncio.run(scenario())
    rendered = list(leaked_sources)
    for rec in caplog.records:
        rendered.append(rec.getMessage())
        rendered.append(repr(rec.args))
        rendered.append(str(rec.msg))
        if rec.exc_info:
            rendered.append(repr(rec.exc_info[1]))
        if rec.exc_text:
            rendered.append(rec.exc_text)
    rendered.append(caplog.text)
    blob = "\n".join(rendered)
    for k in keys:
        assert k not in blob
        assert f"Bearer {k}" not in blob
