# Implementation Plan: LLM Resilience

- [x] 1. Settings: `AGENT_NIM_TIMEOUT_SECONDS`, `AGENT_FALLBACK_TIMEOUT_SECONDS`, `AGENT_PROVIDER_ORDER`, `AGENT_OPENROUTER_MODEL`, `DEEPSEEK_*`; secrets redacted from logs. _Requirements: 1, 2, 3, 7_
- [x] 2. Provider specs with per-provider timeout and configurable order. _Requirements: 1, 2, 3_
- [x] 3. Shrink helper and one retry after 413 or size error on fallbacks. _Requirement: 4_
- [x] 4. `app/agent/outcomes.py`, runner attaches `completed_actions`, handlers store the row and add the note line. _Requirements: 5, 6, 7_
- [x] 5. Tests: `tests/test_llm_resilience.py`, `tests/test_config_agent.py`, `tests/test_failed_turn_outcomes.py`.
- [x] 6. README env table, `.env.example`, this spec.
- [ ] 7. Follow-up: stream plain text answers (tool turns stay non-stream).
- [ ] 8. Follow-up: record actions when the summary call after a limit stop also fails.

## Manual verification

1. Only Groq key set: bot answers.
2. Wrong NIM key: bot answers through the next provider.
3. Upload, forced failure, then "coba ulang": bot says the file is already saved.
4. Logs contain no keys, authorization headers or message text.
