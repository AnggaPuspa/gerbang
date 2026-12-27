# Design: agent harness and eval suite (Phase 7)

Goal: the agent stays accurate with small models because the code around the model helps. No new service, dependency or model call on the normal path.

## Sources used
- Anthropic, [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents): few, clearly separated tools, helpful error messages that steer the model, evaluate tools with realistic tasks.
- Anthropic, [Effective context engineering for AI agents](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents): context is a limited budget, keep the system prompt minimal and non-duplicated, load what is needed just in time.
- Summaries of OpenAI guidance on tool surface size (about twenty functions at the start of a turn, overlap hurts more than count): [notes on the agent-computer interface](https://ericmjl.github.io/autolearn-knowledge-graph/Source-Notes/notes-on-designing-tools-for-agents-the-agent-computer-interface-agentengineering-org).
- LangChain, [Improving deep agents with harness engineering](https://www.langchain.com/blog/improving-deep-agents-with-harness-engineering) and [A recipe for harness hill-climbing with evals](https://www.langchain.com/blog/better-harness-a-recipe-for-harness-hill-climbing-with-evals): change the harness, measure with evals.
- Loop guards and self-verification in open source harnesses ([agent-loop-guard](https://github.com/shu0819-sjy/agent-loop-guard), [agent-loop](https://github.com/Onipounds/agent-loop)): deny repeated calls before execution with a reason fed back to the model; check success claims against tool results; deterministic offline mode for CI.

Content was rephrased for compliance with licensing restrictions.

## Components
| Module | Role |
|---|---|
| `app/agent/router.py` | Deterministic keyword routing from the request (and the last turn for short follow-ups) to tool groups. More than two domains, no signal, images: every tool. `memory_banks` is always offered. Hyphenated names (`drive-hindsight-bridge`, `courses`) count as one word. |
| `app/agent/runner.py` | Uses the router; when the model asks for a tool outside the offered set (or an unknown one) all tools are offered from the next step. Adds the primer, the loop guard and the answer check. Records steps, calls, offered tools and a trace in `AgentResult`. |
| `app/agent/primer.py` | "Konteks sistem": cached bank names, LMS and Drive (MCP) availability, attachment info. Local data only, empty string on any failure. |
| `app/agent/hints.py`, `ToolRegistry` | Unknown tool: closest names. Bad arguments: parameter list. Failure and timeout: next-step hint. Not found: similar names (LMS), known banks (memory). |
| `app/agent/guards.py` | `LoopGuard`: identical successful call is not run again; one retry after a failure, then stop; a tool failing 3 times is blocked. `verify_answer`: on action requests, a success claim (tersimpan, terkirim, dihapus, dikumpulkan) without a successful write tool result gets an honest note appended. Negated or conditional sentences are ignored. |
| `app/agent/guard_retry.py` | Auto-retry for unbacked claims: `detect_unbacked_claims` (in `guards.py`) finds the kinds; the runner drops the draft, adds an internal correction message and loops once with the same tools (never twice per turn, skipped when under 5 s or no step is left). If the retry still claims, the whole reply becomes an honest fallback (`fallback_text`) and `AgentResult.guard_fallback` is set; the handler then stores only the user message. A pending confirmation card counts as backed. The guard note is stripped from replies and dropped from stored history on load. |
| `app/agent/prompts.py` | Duplicate lines removed, two lines added (use hints, use the system context). |
| `app/agent/evals/` | 30 scenarios, side-effect free tool copies with the real names, schemas, groups and risks, a scripted model (offline) and a live runner. |

## Switches
- `AGENT_TOOL_FILTER` (default true). The other parts have no env var; `AgentConfig` flags (`loop_guard`, `verify_answers`, `primer`) and `ToolRegistry.hints` exist so the evals can reproduce the old behavior.
- Confirmation cards, routine restrictions, limits and logging rules are unchanged.

## Evals
- Offline (part of pytest): `python -m app.agent.evals`, `--compare` for new vs legacy harness. `baseline.json` is the legacy score recorded before Phase 7 behavior was switched on (`--write-baseline`).
- Live (manual): `python -m app.agent.evals --live [--compare] [--only NAME] [--out report.json]` reads the provider settings from the environment or `.env`. Tools are stubs, so no Telegram message is sent and no data changes. Scenarios that script a misbehaving model (`offline_only`) are skipped.
- Checks per scenario: tools offered and hidden, tool paths (alternatives allowed), handlers that ran or must not run, confirmation stop, no clarifying question, no false success claim, steps and calls, system context.

## Limits
- The router is keyword based: a request without any keyword gets every tool by design.
- The answer check only recognises common Indonesian claim words and only on action requests.
- The legacy baseline reproduces the old behavior through flags; the memory and LMS "not found" hints are not toggled.

## Addendum: short follow-ups and closing offers
- `_CHAT_RULES` has a "Follow-up dan penutup" block: a short approval answers the previous offer and is executed at once (no re-asking, no menu); with a branching offer the most relevant option is done and the assumption is stated in one sentence; clarification only when no reading dominates and a wrong pick is hard to undo; closing offers are at most one yes/no step; numbered lists only for real tool-result choices, never a "Lainnya" option. An approval word does not bypass confirmation cards. Routine prompts are unchanged.
- `app/agent/context.py` `shorten(text, 1500)` replaces head-only truncation: about 60% head and 40% tail (tail over 500 chars), joined by ` […] `, cut on whitespace, never longer than the limit, so it is idempotent. Applied to both user and assistant rows on append.
- Scenarios `setuju_singkat_langsung_kerjakan` and `setuju_singkat_hapus_tetap_konfirmasi` (35 total). They check the prompt rules, the criteria against a rigid menu and the confirmation card. Variants ("gas", "lanjut", "iya boleh") and the truncation path are parametrized in `tests/test_agent_followup_evals.py`. Scripted models cannot prove real model behavior; use `--live` for that.

