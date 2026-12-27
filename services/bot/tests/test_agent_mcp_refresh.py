"""Background MCP refresh with ttl and failure backoff (task 10.1 gap).

Requirements 9.2, 9.7. No network; the provider is a fake.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from app.agent import handlers
from app.agent.setup import AgentBundle, AgentToolRegistry

TTL = 300.0


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeProvider:
    def __init__(self) -> None:
        self.ok = True
        self.calls = 0
        self.gate: asyncio.Event | None = None
        self.names = ["mcp_a"]

    async def refresh(self) -> bool:
        self.calls += 1
        if self.gate is not None:
            await self.gate.wait()
        return self.ok

    async def tools(self) -> list[Any]:
        from app.agent.tools import Risk, Tool

        async def handler(ctx: Any, args: dict) -> str:
            return "x"

        return [
            Tool(name=n, description="d", schema={"type": "object", "properties": {}},
                 risk=Risk.READ, handler=handler, status="s", group="mcp")
            for n in self.names
        ]


def make(provider: FakeProvider | None, clock: Clock) -> AgentBundle:
    config = SimpleNamespace(mcp_tools_ttl_seconds=TTL)
    return AgentBundle(
        runner=None, config=config, registry=AgentToolRegistry(), llm=None,  # type: ignore[arg-type]
        mcp_client=None, mcp_provider=provider, http=None, clock=clock,  # type: ignore[arg-type]
    )


async def settle(bundle: AgentBundle) -> None:
    task = bundle._mcp_task
    if task is not None:
        await task
    await asyncio.sleep(0)


def run(coro):
    return asyncio.run(coro)


def test_no_task_when_mcp_not_configured():
    async def main():
        b = make(None, Clock())
        b.maybe_refresh_mcp()
        assert b._mcp_task is None

    run(main())


def test_schedules_once_and_not_again_while_running():
    async def main():
        p = FakeProvider()
        p.gate = asyncio.Event()
        b = make(p, Clock())
        b.maybe_refresh_mcp()
        first = b._mcp_task
        assert first is not None
        b.maybe_refresh_mcp()
        b.maybe_refresh_mcp()
        assert b._mcp_task is first
        await asyncio.sleep(0)
        assert p.calls == 1
        p.gate.set()
        await settle(b)
        assert b._mcp_task is None
        assert b.registry.mcp_names() == ["mcp_a"]

    run(main())


def test_ttl_respected_after_success():
    async def main():
        clock = Clock()
        p = FakeProvider()
        b = make(p, clock)
        b.maybe_refresh_mcp()
        await settle(b)
        assert p.calls == 1
        clock.t += TTL - 1
        b.maybe_refresh_mcp()
        assert b._mcp_task is None
        clock.t += 2
        b.maybe_refresh_mcp()
        assert b._mcp_task is not None
        await settle(b)
        assert p.calls == 2

    run(main())


def test_backoff_60s_after_failure_then_retry():
    async def main():
        clock = Clock()
        p = FakeProvider()
        p.ok = False
        b = make(p, clock)
        b.maybe_refresh_mcp()
        await settle(b)
        assert p.calls == 1 and b.registry.mcp_names() == []
        clock.t += 59
        b.maybe_refresh_mcp()
        assert b._mcp_task is None
        clock.t += 2
        p.ok = True
        b.maybe_refresh_mcp()
        assert b._mcp_task is not None
        await settle(b)
        assert p.calls == 2 and b.registry.mcp_names() == ["mcp_a"]

    run(main())


def test_failed_refresh_keeps_old_tools():
    async def main():
        clock = Clock()
        p = FakeProvider()
        b = make(p, clock)
        assert await b.refresh_mcp_tools() is True
        p.ok = False
        clock.t += TTL + 1
        b.maybe_refresh_mcp()
        await settle(b)
        assert b.registry.mcp_names() == ["mcp_a"]
        assert b._mcp_last_ok is False

    run(main())


def test_provider_exception_never_escapes():
    async def main():
        p = FakeProvider()

        async def boom() -> bool:
            raise RuntimeError("down")

        p.refresh = boom  # type: ignore[method-assign]
        b = make(p, Clock())
        b.maybe_refresh_mcp()
        await settle(b)
        assert b._mcp_last_ok is False

    run(main())


def test_maybe_refresh_without_running_loop_does_not_raise():
    b = make(FakeProvider(), Clock())
    b.maybe_refresh_mcp()  # create_task fails with no loop; must be swallowed
    assert b._mcp_task is None


class _Msg:
    text = "halo"


def _update_context(agent: Any):
    bot_data = {"agent": agent, "store": object()}
    ctx = SimpleNamespace(application=SimpleNamespace(bot_data=bot_data), bot_data=bot_data)
    update = SimpleNamespace(effective_message=_Msg())
    return update, ctx


def test_agent_message_calls_maybe_refresh_without_awaiting(monkeypatch):
    calls: list[str] = []

    class Agent:
        config = SimpleNamespace(context_turns=0, context_idle_hours=1)

        def maybe_refresh_mcp(self):
            calls.append("kick")

    async def fake_run(update, context, req, photo, **kwargs):
        calls.append("run")
        return None

    monkeypatch.setattr(handlers, "_run_agent", fake_run)
    update, ctx = _update_context(Agent())
    run(handlers.agent_message(update, ctx))
    assert calls == ["kick", "run"]


def test_agent_message_works_with_double_lacking_method(monkeypatch):
    ran: list[int] = []

    class Agent:
        config = SimpleNamespace(context_turns=0, context_idle_hours=1)

    async def fake_run(update, context, req, photo, **kwargs):
        ran.append(1)
        return None

    monkeypatch.setattr(handlers, "_run_agent", fake_run)
    update, ctx = _update_context(Agent())
    run(handlers.agent_message(update, ctx))
    assert ran == [1]
