# Tasks: agent harness and eval suite (Phase 7)

- [x] 1. Router (`app/agent/router.py`) and `ToolRegistry.openai_tools(groups, core)`
- [x] 2. Runner: filter with escape hatch and minimum-tools fallback, primer, loop guard, answer check, run statistics
- [x] 3. Hints (`app/agent/hints.py`) in the registry, memory and LMS tools
- [x] 4. Guards (`app/agent/guards.py`)
- [x] 5. Primer (`app/agent/primer.py`), `HindsightReader.cached_banks`
- [x] 6. Prompt cleanup and `AGENT_TOOL_FILTER`
- [x] 7. Eval suite (`app/agent/evals/`), baseline, CLI (`python -m app.agent.evals`)
- [x] 8. Tests (`tests/test_agent_harness.py`), README, `.env.example`
- [ ] 9. Manual: run `python -m app.agent.evals --live --compare` with the production provider and keep the report
