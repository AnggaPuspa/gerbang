# Requirements: Media Perception Worker

## Introduction

`gerbang-bot` reads photos, scanned PDFs and (optionally) voice notes through a worker without tools. The Main Agent (NVIDIA NIM) stays text-only and `AGENT_TOOL_FILTER` keeps its default `false`. The worker returns plain text, fenced as data, and the Main Agent answers from it.

## Requirements

1. **Separation.** Photos and scanned PDFs are never sent to the Main Agent as images. The worker has no tools and no access to memory, files or the LMS. Its output is fenced as untrusted data.
2. **Photo chain.** Photos go through Groq `qwen/qwen3.8-27b`, then OpenRouter `nvidia/nemotron-3.5-super-vl:free`, then Mistral vision only when `MISTRAL_API_KEY` is set. Order comes from `MEDIA_VISION_CHAIN`.
3. **Scanned PDF.** The bot extracts local text with `pypdf` first. Text shorter than `MEDIA_SCAN_MIN_CHARS` marks a scan candidate. Up to `MEDIA_SCAN_MAX_PAGES` embedded page images go through the document chain. Mistral OCR is the last step and runs only with `MEDIA_PAID_OCR=true` and `MISTRAL_API_KEY`.
4. **Voice.** With `MEDIA_VOICE_TO_AGENT=true` voice goes through OpenRouter whisper, then Groq `whisper-large-v3-turbo`, then Mistral Voxtral (optional). With the default `false`, capture behaves as before. When voice goes to the agent, capture does not run. If all transcription fails, capture runs.
5. **Fallback.** Rate limit, timeout, auth and server errors move to the next provider. A provider without a key is skipped. One attempt per provider per media. Rotation inside `OPENROUTER_API_KEYS` counts as one attempt.
6. **Limits.** Images above `MEDIA_IMAGE_MAX_BYTES`, PDFs above `MEDIA_PDF_MAX_MB` and results above `MEDIA_RESULT_MAX_CHARS` are rejected or truncated. One media is read at a time.
7. **Privacy.** Nothing is written to disk. Logs hold provider, status, duration and kind only. `MISTRAL_API_KEY` is redacted from logs.
8. **Rollback.** `MEDIA_WORKER_ENABLED=false` restores the old behavior. `MEDIA_LEGACY_IMAGE_TO_AGENT=true` sends photos to the Main Agent as before.
9. **Config.** All variables are optional with these defaults: `MEDIA_WORKER_ENABLED=true`, `MEDIA_VISION_CHAIN=groq,openrouter`, `MEDIA_DOC_CHAIN=groq,openrouter`, `MEDIA_AUDIO_CHAIN=openrouter,groq`, `MEDIA_GROQ_VISION_MODEL=qwen/qwen3.8-27b`, `MEDIA_GROQ_AUDIO_MODEL=whisper-large-v3-turbo`, `MEDIA_OPENROUTER_VISION_MODEL=nvidia/nemotron-3.5-super-vl:free`, `MEDIA_IMAGE_MAX_BYTES=1572864`, `MEDIA_PDF_MAX_MB=6`, `MEDIA_SCAN_MIN_CHARS=40`, `MEDIA_SCAN_MAX_PAGES=2`, `MEDIA_PAID_OCR=false`, `MEDIA_RESULT_MAX_CHARS=1500`, `MEDIA_TIMEOUT_SECONDS=45`, `MEDIA_VOICE_TO_AGENT=false`, `MEDIA_LEGACY_IMAGE_TO_AGENT=false`, `MISTRAL_API_KEY` (empty), `MISTRAL_OCR_MODEL=mistral-ocr-latest`, `MISTRAL_AUDIO_MODEL=voxtral-mini-latest`, `MISTRAL_VISION_MODEL=mistral-small-latest`, `MISTRAL_BASE_URL`. A bad value stops startup with a log line naming the variable.
10. **Quotas documented.** The README lists the free-tier limits of Groq and OpenRouter and the paid nature of the Mistral API.
