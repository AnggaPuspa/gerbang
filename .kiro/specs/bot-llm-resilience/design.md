# Design: LLM Resilience

## Providers

`app/agent/config.py` builds a `ProviderSpec` per name and orders them by `Settings.agent_provider_order`. `ProviderSpec.timeout` is the read timeout for that provider. `LlmClient._try` uses `min(spec.timeout, time left to the deadline)`. This follows the httpx model where the read timeout is the wait for the next chunk of data (httpx timeouts page). NIM keeps 120 s because its thinking model may send nothing for a long time.

OpenRouter and DeepSeek use the same OpenAI-compatible request path. Model IDs are configuration, not code, because the DeepSeek and NIM catalogs change (DeepSeek docs list `deepseek-flash` and `deepseek-v4-pro` at the time of writing; the NIM catalog lists `deepseek-ai/deepseek-v4-flash` among others). OpenRouter errors follow the codes in its error docs: 429 cools the provider down, 401/403 use the auth cooldown, 402/408/502/503 and others fall through to the next provider.

## Shrink

`app/agent/shrink.py` is a pure function. It caps system and message text, caps tool results, shortens tool descriptions and drops image parts. `LlmClient` calls it once for a fallback after 413 or a size/token error.

## Streaming decision

Streaming is not implemented. The acceptance need is a configurable timeout, which the read timeout covers. Streaming would need assembling `tool_calls` argument deltas across events (the OpenAI guide treats function call argument deltas as separate events and streamed text as provisional until completion), which risks half-built tool calls and changes the tested non-stream path. Follow-up: stream only plain text answers, keep tool turns non-stream.

## Failed turn after an action

`app/agent/outcomes.py` turns `ToolRecord`s (successful write tools only) into at most 5 result lines of 160 characters, URLs removed. `AgentRunner.run` wraps `llm.complete`; on `AgentUnavailable` or `AgentTimeout` it sets `exc.completed_actions` and re-raises, so the exception types are unchanged. `handlers._run_agent` receives `context_user_text`, stores user text plus `Aksi berhasil sebelum gagal: ...` through `chat_context.append`, and appends `copy.AGENT_ACTION_NOTE` to the failure reply. The row is not a guard note (`has_guard_note` is false) and the guard only inspects the model's draft against this turn's tool records, so the row does not trigger it.

When a turn ends by the step/time limit and the summary call also fails, the fixed limit message is shown as before; the action record is not added in that path (known gap).
