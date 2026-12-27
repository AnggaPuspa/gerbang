"""The agent loop: model call, tool calls, limits, pending confirmation.

Limits, risk and confirmation are enforced here, not by the prompt. Nothing
in this module logs user text, tool arguments or tool results; only tool names,
exception type names and counts.
"""
from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Literal

from app.agent import copy, pending as pending_mod
from app.agent.config import AgentConfig
from app.agent.llm import AgentTimeout, AgentUnavailable, LlmClient, LlmReply  # noqa: F401
from app.agent.guard_retry import (
    RETRY_MIN_SECONDS,
    correction_message,
    fallback_text,
    strip_guard_notes,
)
from app.agent.guards import LoopGuard, ToolRecord, detect_unbacked_claims, verify_answer
from app.agent import trace as trace_mod
from app.agent.outcomes import completed_actions
from app.agent.primer import build_primer
from app.agent.prompts import QUIET, chat_system_prompt, is_quiet_reply, routine_system_prompt  # noqa: F401
from app.agent.tail import build_tail
from app.agent.router import CORE_TOOLS, select_groups
from app.agent.tools import Risk, Tool, ToolContext, ToolRegistry

log = logging.getLogger(__name__)

RESULT_LIMIT_REACHED = "Error: batas tool tercapai"
RESULT_NEEDS_CONFIRM_ROUTINE = "butuh konfirmasi, tidak dijalankan"
SUMMARY_GRACE_SECONDS = 15.0

StatusFn = Callable[[str], Awaitable[None]]
MIN_FILTERED_TOOLS = 2


@dataclass
class AgentRequest:
    text: str
    images: tuple[bytes, ...] = ()
    mode: Literal["chat", "routine"] = "chat"
    context: list[dict] = field(default_factory=list)
    on_status: StatusFn | None = None
    mime: str = "image/jpeg"


@dataclass(frozen=True)
class PendingInfo:
    """A stored pending action. ``summary`` is RAW; escape it before sending as HTML."""

    token: str
    tool: str
    summary: str
    args: dict = field(default_factory=dict)


@dataclass
class AgentResult:
    text: str
    pending: PendingInfo | None = None
    used: frozenset[str] = frozenset()
    stopped: str | None = None  # "steps" | "calls" | "time" | None
    provider: str | None = None
    # Run statistics (used by the eval suite; never shown to the user).
    steps: int = 0
    calls: int = 0
    offered: tuple[str, ...] = ()  # tool names offered at the first step
    trace: tuple[tuple[str, str], ...] = ()  # (tool, outcome kind) in call order
    blocked: int = 0  # calls refused by the loop guard
    buttons: tuple = ()  # PreviewButton items for the final answer (chat mode only)
    guard_fallback: bool = False  # reply replaced by the honest fallback; do not store it
    actions: tuple[str, ...] = ()  # session trace lines (app.agent.trace), kept in the chat context


def confirmation_html(summary: str) -> str:
    """Confirmation message for a pending action with the dynamic summary escaped."""
    return (
        f"{copy.CONFIRM_TITLE}\n<b>{html.escape(summary)}</b>\n\n{copy.CONFIRM_PROMPT}"
    )


_LIMIT_NOTES = {
    "steps": copy.LIMIT_STEPS_NOTE,
    "calls": copy.LIMIT_TOOLS_NOTE,
    "time": copy.LIMIT_TIME_NOTE,
}


def _call_writes(tool: Tool, raw_args: str) -> bool:
    """True when this call can change data: per-call risk (risk_fn) on the parsed arguments."""
    try:
        args = json.loads(raw_args) if raw_args and raw_args.strip() else {}
    except (ValueError, TypeError):
        args = {}
    if not isinstance(args, dict):
        args = {}
    return tool.effective_risk(args) is not Risk.READ


class AgentRunner:
    def __init__(
        self,
        llm: LlmClient,
        registry: ToolRegistry,
        config: AgentConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._llm = llm
        self._registry = registry
        self._config = config
        self._clock = clock
        self._now_fn = now_fn

    # ------------------------------------------------------------ helpers
    @staticmethod
    async def _status(req: AgentRequest, text: str) -> None:
        if req.on_status is None:
            return
        try:
            await req.on_status(text)
        except Exception as exc:  # noqa: BLE001 - status is best effort
            log.debug("status callback failed: %s", type(exc).__name__)

    def _user_message(self, req: AgentRequest, tail: str = "") -> tuple[dict, bool]:
        text = req.text + tail
        if req.images:
            b64 = base64.b64encode(req.images[0]).decode("ascii")
            content: Any = [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": f"data:{req.mime};base64,{b64}"}},
            ]
            return {"role": "user", "content": content}, True
        return {"role": "user", "content": text}, False

    async def _summarize(
        self, messages: list[dict], need_vision: bool, stopped: str, used: frozenset[str]
    ) -> AgentResult:
        hint = f"Batas kerja tercapai. Tolong {copy.LIMIT_SUMMARY_HINT}."
        deadline = self._clock() + SUMMARY_GRACE_SECONDS
        try:
            reply = await self._llm.complete(
                [*messages, {"role": "system", "content": hint}],
                tools=[],
                need_vision=need_vision,
                deadline=deadline,
            )
        except (AgentUnavailable, AgentTimeout) as exc:
            log.warning("summary call failed: %s", type(exc).__name__)
            return AgentResult(copy.LIMIT_FIXED_MESSAGE, None, used, stopped, None)
        content = (reply.content or "").strip()
        if not content:
            return AgentResult(copy.LIMIT_FIXED_MESSAGE, None, used, stopped, reply.provider)
        text = f"{_LIMIT_NOTES[stopped]}\n\n{content}"
        return AgentResult(text, None, used, stopped, reply.provider)

    # --------------------------------------------------------------- loop
    async def run(self, req: AgentRequest, ctx: ToolContext) -> AgentResult:
        records: list[ToolRecord] = []
        try:
            return await self._run(req, ctx, records)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Whatever ended the turn, keep what already happened so the caller can remember it.
            exc.completed_actions = completed_actions(records)  # type: ignore[attr-defined]
            exc.trace_lines = trace_mod.build_lines(records, cut=True)  # type: ignore[attr-defined]
            raise

    async def _run(self, req: AgentRequest, ctx: ToolContext, records: list[ToolRecord]) -> AgentResult:
        cfg = self._config
        routine = req.mode == "routine"
        now = ctx.now if isinstance(ctx.now, datetime) else self._now_fn()
        system = routine_system_prompt() if routine else chat_system_prompt()
        attachment = getattr(ctx, "attachment", None)
        if cfg.primer:
            primer = await build_primer(ctx.bot_data)
            if primer:
                system = f"{system}\n\n{primer}"
        # Time and service status go to the end of this one message (never persisted).
        tail = build_tail(now, ctx.bot_data, self._registry)
        user_msg, need_vision = self._user_message(req, tail)
        history = [] if routine else [dict(m) for m in req.context]
        messages: list[dict] = [{"role": "system", "content": system}, *history, user_msg]

        max_steps = cfg.routine_max_steps if routine else cfg.max_steps
        timeout = cfg.routine_timeout_seconds if routine else cfg.timeout_seconds
        deadline = self._clock() + timeout
        all_tools = self._registry.openai_tools(allow_destructive=not routine)
        tools = all_tools
        if cfg.tool_filter and not routine:
            groups = select_groups(
                req.text,
                history,
                has_images=bool(req.images),
                attachment=bool(attachment),
                recent=getattr(ctx, "recent", None) is not None,
            )
            if groups is not None:
                narrowed = self._registry.openai_tools(
                    allow_destructive=True, groups=groups, core=CORE_TOOLS
                )
                # A domain with (almost) no tools loaded, e.g. the Drive MCP is down:
                # offering only that would hide everything else, so keep all tools.
                extra = [t for t in narrowed if t["function"]["name"] not in CORE_TOOLS]
                if len(extra) >= MIN_FILTERED_TOOLS:
                    tools = narrowed
        offered_names = tuple(t["function"]["name"] for t in tools)
        offered_set = set(offered_names)
        guard = LoopGuard() if cfg.loop_guard else None
        trace: list[tuple[str, str]] = []
        steps_used = 0

        def finish(result: AgentResult) -> AgentResult:
            if result.pending is None:
                result.text = strip_guard_notes(result.text)
                if cfg.verify_answers and not result.guard_fallback:
                    result.text = verify_answer(result.text, req.text, records)
            result.steps = steps_used
            result.calls = calls_used
            result.offered = offered_names
            result.trace = tuple(trace)
            result.blocked = guard.blocked if guard else 0
            if not routine:
                pend = (result.pending.tool, result.pending.args) if result.pending else None
                result.actions = trace_mod.build_lines(records, pend)
            if req.mode == "chat" and result.pending is None:
                result.buttons = tuple(getattr(ctx, "preview_buttons", ()) or ())
            return result

        calls_used = 0
        used: set[str] = set()
        provider: str | None = None
        stopped: str | None = None
        retry_used = False

        await self._status(req, copy.STATUS_THINKING)

        for _step in range(max_steps):
            if self._clock() >= deadline:
                stopped = "time"
                break
            try:
                reply = await self._llm.complete(
                    messages, tools=tools, need_vision=need_vision, deadline=deadline
                )
            except (AgentUnavailable, AgentTimeout):
                raise  # run() attaches what already happened (a retry must not redo it)
            steps_used += 1
            provider = reply.provider
            if not reply.tool_calls:
                draft = strip_guard_notes(reply.content or "")
                kinds = (
                    detect_unbacked_claims(draft, req.text, records) if cfg.verify_answers else []
                )
                if not kinds:
                    return finish(AgentResult(draft, None, frozenset(used), None, provider))
                can_retry = (
                    not retry_used
                    and _step + 1 < max_steps
                    and deadline - self._clock() >= RETRY_MIN_SECONDS
                )
                if can_retry:
                    retry_used = True
                    log.info("guard retry: unbacked claims kinds=%s", ",".join(kinds))
                    messages.append({"role": "assistant", "content": draft})
                    messages.append({"role": "user", "content": correction_message(kinds)})
                    continue
                log.info("guard fallback: unbacked claims kinds=%s", ",".join(kinds))
                result = AgentResult(
                    fallback_text(kinds), None, frozenset(used), None, provider, guard_fallback=True
                )
                return finish(result)

            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content or None,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": c.arguments},
                        }
                        for c in reply.tool_calls
                    ],
                }
            )

            calls = reply.tool_calls
            for i, call in enumerate(calls):
                if calls_used >= cfg.max_tool_calls or self._clock() >= deadline:
                    stopped = "calls" if calls_used >= cfg.max_tool_calls else "time"
                    for rest in calls[i:]:
                        messages.append(
                            {"role": "tool", "tool_call_id": rest.id, "content": RESULT_LIMIT_REACHED}
                        )
                    break

                tool = self._registry.get(call.name)
                if tools is not all_tools and (tool is None or call.name not in offered_set):
                    # The model needs a tool we did not offer: open everything from now on.
                    tools = all_tools
                    offered_set = {t["function"]["name"] for t in all_tools}
                    log.info("tool filter opened: model asked for an unlisted tool")
                calls_used += 1  # a refused repeat still uses the tool-call budget
                if guard is not None:
                    blocked_text = guard.check(call.name, call.arguments)
                    if blocked_text is not None:
                        trace.append((call.name, "blocked"))
                        messages.append(
                            {"role": "tool", "tool_call_id": call.id, "content": blocked_text}
                        )
                        continue
                if tool is not None:
                    await self._status(req, tool.status)
                # The registry measures its deadline with time.monotonic().
                exec_deadline = time.monotonic() + (deadline - self._clock())
                outcome = await self._registry.execute(
                    ctx,
                    call.name,
                    call.arguments,
                    deadline=exec_deadline,
                    tool_timeout=cfg.tool_timeout_seconds,
                    output_chars=cfg.tool_output_chars,
                )

                trace.append((call.name, outcome.kind))
                if outcome.kind == "confirm":
                    if routine or outcome.pending is None:
                        messages.append(
                            {"role": "tool", "tool_call_id": call.id,
                             "content": RESULT_NEEDS_CONFIRM_ROUTINE}
                        )
                        continue
                    spec = outcome.pending
                    store = ctx.bot_data["store"]
                    token = pending_mod.create(store, spec.tool, spec.args, spec.summary, ctx.now)
                    messages.append(
                        {"role": "tool", "tool_call_id": call.id,
                         "content": copy.CONFIRM_PENDING_RESULT}
                    )
                    for rest in calls[i + 1:]:
                        messages.append(
                            {"role": "tool", "tool_call_id": rest.id,
                             "content": copy.CONFIRM_SKIPPED_RESULT}
                        )
                    log.info("pending action created tool=%s", spec.tool)
                    info = PendingInfo(token, spec.tool, spec.summary, dict(spec.args))
                    return finish(
                        AgentResult(
                            f"{copy.CONFIRM_TITLE}\n\n{copy.CONFIRM_PROMPT}",
                            info,
                            frozenset(used),
                            None,
                            provider,
                        )
                    )

                if tool is not None and tool.group:
                    used.add(tool.group)
                if guard is not None:
                    guard.record(call.name, call.arguments, outcome.kind, outcome.text)
                records.append(
                    ToolRecord(
                        call.name,
                        outcome.kind,
                        outcome.text,
                        tool is not None and _call_writes(tool, call.arguments),
                        call.arguments or "",
                    )
                )
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": outcome.text}
                )
            if stopped is not None:
                break
        else:
            stopped = "steps"

        if stopped is None:  # defensive: loop left via break without a reason
            stopped = "steps"
        log.info("agent limit reached: %s", stopped)
        result = await self._summarize(messages, need_vision, stopped, frozenset(used))
        if result.provider is None:
            result.provider = provider
        return finish(result)
