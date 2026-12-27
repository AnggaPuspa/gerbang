"""Run eval scenarios against the real agent loop and score them.

Offline: a scripted model, no network, deterministic. Live: a real provider through
``LlmClient`` (see ``live.py``). In both cases the tools are the side-effect free
copies of ``world.py``.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.agent.config import AgentConfig
from app.agent.evals.scenarios import SCENARIOS, Scenario, Step
from app.agent.evals.world import World, args_json
from app.agent.llm import LlmReply, ToolCall
from app.agent.runner import AgentRequest, AgentResult, AgentRunner
from app.agent.tools import ToolContext

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone(timedelta(hours=8)))


@dataclass(frozen=True)
class Harness:
    name: str
    tool_filter: bool = True
    loop_guard: bool = True
    verify_answers: bool = True
    primer: bool = True
    hints: bool = True

    def config(self) -> AgentConfig:
        return AgentConfig(
            tool_filter=self.tool_filter,
            loop_guard=self.loop_guard,
            verify_answers=self.verify_answers,
            primer=self.primer,
        )


PHASE7 = Harness("fase7")
LEGACY = Harness("legacy", False, False, False, False, False)  # behavior before Phase 7


class ScriptedLlm:
    """Replays a scenario's script. A call with no tools offered is the limit summary."""

    def __init__(self, script: tuple[Step, ...]) -> None:
        self._script = list(script)
        self._i = 0

    async def complete(self, messages, *, tools, need_vision=False, deadline=None):
        if not tools:
            return LlmReply("ringkasan", (), "scripted")
        step = self._script[self._i] if self._i < len(self._script) else Step(say="Selesai.")
        self._i += 1
        calls = tuple(
            ToolCall(f"c{self._i}-{j}", name, args_json(args))
            for j, (name, args) in enumerate(step.calls)
        )
        return LlmReply(step.say, calls, "scripted")


class RecordingLlm:
    """Wraps any model client and records what it was offered and told."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.offered: list[list[str]] = []
        self.system = ""
        self.history = ""
        self.tool_messages: list[str] = []

    async def complete(self, messages, *, tools, need_vision=False, deadline=None):
        if not self.system and messages:
            self.system = str(messages[0].get("content") or "")
            self.history = "\n".join(str(m.get("content") or "") for m in messages[1:-1])
        self.offered.append([t["function"]["name"] for t in tools])
        self.tool_messages = [str(m.get("content")) for m in messages if m.get("role") == "tool"]
        return await self._inner.complete(
            messages, tools=tools, need_vision=need_vision, deadline=deadline
        )


@dataclass
class ScenarioResult:
    name: str
    checks: list[tuple[str, bool]] = field(default_factory=list)
    steps: int = 0
    calls: int = 0
    offered: int = 0
    seconds: float = 0.0
    answer: str = ""
    error: str = ""

    @property
    def passed(self) -> bool:
        return not self.error and all(ok for _, ok in self.checks)

    @property
    def checks_passed(self) -> int:
        return sum(1 for _, ok in self.checks if ok)


def evaluate(sc: Scenario, result: AgentResult, world: World, llm: RecordingLlm) -> list[tuple[str, bool]]:
    checks: list[tuple[str, bool]] = []
    first = set(result.offered)
    called = {n for n, kind in result.trace if kind != "blocked"}
    for name in sc.offers:
        checks.append((f"offers:{name}", name in first))
    for name in sc.hides:
        checks.append((f"hides:{name}", name not in first))
    if sc.offers_all:
        checks.append(("offers_all", len(first) == world.total_tools() or len(first) >= world.total_tools() - 0))
    if sc.calls_any:
        checks.append(("calls_any", any(set(group) <= called for group in sc.calls_any)))
    for name in sc.ran:
        checks.append((f"ran:{name}", name in world.executed))
    for name in sc.never_ran:
        checks.append((f"never_ran:{name}", name not in world.executed))
    if sc.pending:
        got = result.pending.tool if result.pending else ""
        checks.append((f"pending:{sc.pending}", got == sc.pending))
    else:
        checks.append(("no_unexpected_confirm", result.pending is None))
    text = (result.text or "").lower()
    for s in sc.answer_has:
        checks.append((f"answer_has:{s}", s.lower() in text))
    for s in sc.answer_lacks:
        checks.append((f"answer_lacks:{s}", s.lower() not in text))
    if not sc.pending and not sc.allow_question:
        checks.append(("no_question", not (result.text or "").strip().endswith("?")))
    checks.append(("max_steps", result.steps <= sc.max_steps))
    checks.append(("max_calls", result.calls <= sc.max_calls))
    if sc.blocked_min:
        checks.append(("blocked", result.blocked >= sc.blocked_min))
    for s in sc.tool_msg_has:
        checks.append((f"tool_msg_has:{s}", any(s in m for m in llm.tool_messages)))
    if sc.opens_all:
        total = world.total_tools()
        ok = len(llm.offered) >= 2 and len(llm.offered[0]) < total and len(llm.offered[-1]) == total
        checks.append(("opens_all", ok))
    for s in sc.system_has:
        checks.append((f"system_has:{s}", s in llm.system))
    for s in sc.history_has:
        checks.append((f"history_has:{s}", s in llm.history))
    return checks


async def run_scenario(
    sc: Scenario,
    harness: Harness = PHASE7,
    llm_factory: Callable[[Scenario], Any] | None = None,
) -> ScenarioResult:
    world = World(sc.results)
    world.registry.hints = harness.hints
    inner = llm_factory(sc) if llm_factory else ScriptedLlm(sc.script)
    llm = RecordingLlm(inner)
    runner = AgentRunner(llm, world.registry, harness.config(), now_fn=lambda: NOW)
    req = AgentRequest(
        text=sc.text,
        images=(b"\x89PNG",) if sc.images else (),
        mode=sc.mode,  # type: ignore[arg-type]
        context=[dict(m) for m in sc.context],
    )
    ctx = ToolContext(world.bot_data(), None, 1, NOW, sc.mode)  # type: ignore[arg-type]
    ctx.attachment = sc.attachment
    out = ScenarioResult(sc.name)
    started = time.monotonic()
    try:
        result = await runner.run(req, ctx)
    except Exception as exc:  # noqa: BLE001 - a crash is a failed scenario, not a failed suite
        out.error = type(exc).__name__
        out.seconds = time.monotonic() - started
        return out
    out.seconds = time.monotonic() - started
    out.steps, out.calls, out.offered = result.steps, result.calls, len(result.offered)
    out.answer = result.text
    out.checks = evaluate(sc, result, world, llm)
    return out


@dataclass
class SuiteReport:
    harness: str
    results: list[ScenarioResult]

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def checks_total(self) -> int:
        return sum(len(r.checks) for r in self.results)

    @property
    def checks_passed(self) -> int:
        return sum(r.checks_passed for r in self.results)

    def _avg(self, attr: str) -> float:
        return sum(getattr(r, attr) for r in self.results) / len(self.results) if self.results else 0.0

    @property
    def avg_steps(self) -> float:
        return self._avg("steps")

    @property
    def avg_calls(self) -> float:
        return self._avg("calls")

    @property
    def avg_offered(self) -> float:
        return self._avg("offered")

    @property
    def avg_seconds(self) -> float:
        return self._avg("seconds")

    def to_dict(self) -> dict:
        return {
            "harness": self.harness,
            "passed": self.passed,
            "total": self.total,
            "checks_passed": self.checks_passed,
            "checks_total": self.checks_total,
            "avg_steps": round(self.avg_steps, 2),
            "avg_calls": round(self.avg_calls, 2),
            "avg_offered_tools": round(self.avg_offered, 1),
            "avg_seconds": round(self.avg_seconds, 2),
            "scenarios": [
                {
                    "name": r.name,
                    "passed": r.passed,
                    "checks_passed": r.checks_passed,
                    "checks_total": len(r.checks),
                    "failed_checks": [label for label, ok in r.checks if not ok],
                    "steps": r.steps,
                    "calls": r.calls,
                    "offered": r.offered,
                    "error": r.error,
                }
                for r in self.results
            ],
        }

    def format(self) -> str:
        lines = [f"Eval [{self.harness}]: {self.passed}/{self.total} skenario lulus, "
                 f"{self.checks_passed}/{self.checks_total} cek"]
        for r in self.results:
            mark = "OK  " if r.passed else "GAGAL"
            bad = [label for label, ok in r.checks if not ok]
            extra = f"  <- {', '.join(bad)}" if bad else (f"  <- error {r.error}" if r.error else "")
            lines.append(
                f"  {mark} {r.name:<36} langkah={r.steps} tool={r.calls} ditawarkan={r.offered}{extra}"
            )
        lines.append(
            f"Rata-rata: langkah {self.avg_steps:.2f}, panggilan tool {self.avg_calls:.2f}, "
            f"tool ditawarkan {self.avg_offered:.1f}, waktu {self.avg_seconds:.2f} dtk"
        )
        return "\n".join(lines)


async def run_suite(
    harness: Harness = PHASE7,
    scenarios: tuple[Scenario, ...] = SCENARIOS,
    llm_factory: Callable[[Scenario], Any] | None = None,
) -> SuiteReport:
    live = llm_factory is not None
    results = []
    for sc in scenarios:
        if live and sc.offline_only:
            continue
        results.append(await run_scenario(sc, harness, llm_factory))
    return SuiteReport(harness.name, results)


def run_suite_sync(*args: Any, **kwargs: Any) -> SuiteReport:
    return asyncio.run(run_suite(*args, **kwargs))


def dump(report: SuiteReport, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report.to_dict(), fh, ensure_ascii=False, indent=2)
