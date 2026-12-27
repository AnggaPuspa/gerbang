# Requirements: LLM Resilience

## Introduction

The agent must keep answering when NVIDIA NIM is slow or down, and a turn that fails after a successful action must not lead to a repeated or wrongly reported action on "coba ulang".

## Requirements

1. **Configurable timeouts.** The NIM read timeout is `AGENT_NIM_TIMEOUT_SECONDS` (default 120, range 10-600). Other providers use `AGENT_FALLBACK_TIMEOUT_SECONDS` (default 45, range 5-300). Both are capped by the request deadline.
2. **Provider order.** `AGENT_PROVIDER_ORDER` (default `nim,openrouter,deepseek,gemini,groq`) sets the order. Unknown or repeated names stop startup with a message naming the variable. Providers without key and model are skipped.
3. **New fallbacks.** OpenRouter (`AGENT_OPENROUTER_MODEL`, first `OPENROUTER_API_KEYS` entry) and DeepSeek (`DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL`, `DEEPSEEK_BASE_URL`). No model name is required by code.
4. **Smaller retry.** A fallback that answers 413 or a size/token error is retried once with a shortened request. The primary provider is not shrunk.
5. **Remember successful actions.** When a turn fails (all providers unavailable, or timeout) after at least one successful write tool, the chat context stores the user text and one assistant row `Aksi berhasil sebelum gagal: <results>`. The next turn sends it to the model.
6. **Friendly failure.** The existing messages stay. One extra line, `Catatan: tadi sudah berhasil, <result>`, is added only when an action succeeded.
7. **Privacy.** No API key, authorization header or user message text is logged. The stored row has tool result lines only, no URLs, at most 5 lines of 160 characters. File names and paths are not added to logs.
8. **No prompt growth.** System prompt text is unchanged.

## Sources actually fetched

- httpx timeouts (connect, read, write, pool; the read timeout is the wait for a chunk of data): https://www.python-httpx.org/advanced/timeouts/
- OpenRouter errors (401, 402, 408, 429, 502, 503; errors during generation can appear in a 200 body): https://openrouter.ai/docs/api-reference/errors
- OpenRouter limits (limits are global per account, free-model request caps, 429): https://openrouter.ai/docs/api-reference/limits
- DeepSeek API (base URL `https://api.deepseek.com`, OpenAI-compatible, `stream` optional; current model names are listed there and change): https://api-docs.deepseek.com/
- NVIDIA NIM LLM APIs (endpoint `POST /v1/chat/completions` on `integrate.api.nvidia.com`, model catalog): https://docs.api.nvidia.com/nim/reference/llm-apis
- OpenAI streaming guide (SSE events, text is provisional until completion, function call argument deltas are separate events): https://developers.openai.com/api/docs/guides/streaming-responses
