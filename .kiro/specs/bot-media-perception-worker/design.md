# Design: Media Perception Worker

## Flow

```
Telegram -> dispatch -> MediaWorker -> text (fenced as data) -> Main Agent (NIM, text only) -> tools
```

`build_facts` and `dispatch` route photos, image documents, Drive-upload PDFs and (with the flag) voice to the worker hooks in `app/agent/handlers.py`. `main._setup_media` puts the worker in `bot_data["media"]` only when it is enabled and at least one provider is configured.

## Modules (`app/media/`)

| Module | Role |
|---|---|
| `config.py` | `MediaSettings`, env parsing and validation |
| `chain.py` | Provider chain, cooldowns, one attempt per provider |
| `providers.py` | Groq and OpenRouter vision (chat completions, no `tools`, no history) |
| `providers_mistral.py` | Mistral vision and Mistral OCR |
| `providers_audio.py` | OpenRouter (wraps the capture transcriber), Groq and Mistral multipart transcription |
| `service.py` | `MediaWorker`: single-flight lock, `read_image`, `read_pdf_scan`, `transcribe` |
| `handlers.py` | Photo and document flows |
| `voice.py` | Voice flow (`voice_via_worker`) |
| `pdf_images.py`, `pdf_scan.py` | Embedded page images and the per-page scan |
| `prompts.py` | Worker prompts and reply parser |
| `result.py` | Fenced, truncated formatting (`foto`, `dokumen-scan`, transcript) |

## Provider request shapes

- **Groq vision:** `POST {GROQ_BASE_URL}/chat/completions`, image as a `data:` URL in an `image_url` part, no `tools`.
- **OpenRouter vision:** same shape through the existing router, so key rotation and cooldowns are reused.
- **Groq transcription:** `POST /audio/transcriptions`, multipart `file`, `model`, `response_format=json`.
- **OpenRouter transcription:** the capture transcriber, unchanged.
- **Mistral transcription:** `POST /v1/audio/transcriptions`, multipart `file` and `model`. Reads field `text`.
- **Mistral OCR:** `POST /v1/ocr`, `document: {type: document_url, document_url: data:application/pdf;base64,...}`, plus `pages` and `include_blocks=false`. Reads `pages[].markdown`.

## Decisions

- **OpenRouter rotation is one attempt.** The worker reuses the router. Trying several keys inside it counts as one provider attempt in the chain.
- **Qwen thinking.** The bot reads only `message.content`, strips any `<think>...</think>` block and sends no reasoning parameters.
- **pypdf low-level XObject walk.** `page.images` needs Pillow, which the 150 MiB container does not carry. `pdf_images.py` walks `/XObject` entries, decodes Flate (cap 16 MB) and JPEG (pixel cap 50M) data itself and tries up to 3 candidate images per page, largest first. PNG predictor streams reuse the original zlib stream as `IDAT`.
- **Legacy flag.** `MEDIA_LEGACY_IMAGE_TO_AGENT` is an emergency switch that restores the old photo path.
- **Voice to agent.** Off by default. When on, capture does not run, so no duplicate note is made. All-fail or a download failure falls back to capture. An empty successful transcript means no speech and stops the chain. A malformed 200 body is a provider failure.
- **Scan path scope.** A PDF scan runs only on the Drive-upload document path (upload enabled, not an LMS submit caption). A text PDF under `MEDIA_SCAN_MIN_CHARS` counts as a scan candidate. Mistral OCR runs only when no page image was read and the PDF was readable.

## Deviations from the PRD and behavior changes

- Image documents above `MEDIA_IMAGE_MAX_BYTES` (but at most `CAPTURE_IMAGE_MAX_BYTES`) are now rejected with the existing too-big message. Before, they reached the agent.
- Photos go through `MEDIA_IMAGE_MAX_BYTES` (1.5 MiB), not the older capture cap.
- Voice-to-agent output is a transcript capped at `min(3000, 2 * MEDIA_RESULT_MAX_CHARS)` characters. The chat history line is `[suara] ` plus the first 300 characters.

## Unverified

- Real provider calls (Groq, OpenRouter, Mistral) and real Telegram files.
- Real memory use on the VPS (target below 150 MiB).
- `docker build`.
- The Mistral transcription response schema. The fetched page showed the request but not the response, so field `text` follows the OpenAI-compatible shape.

## Sources

- Groq rate limits: https://console.groq.com/docs/rate-limits
- Groq vision: https://console.groq.com/docs/vision
- Groq speech to text: https://console.groq.com/docs/speech-to-text
- OpenRouter free models: https://openrouter.ai/collections/free-models
- OpenRouter speech to text: https://openrouter.ai/docs/guides/overview/multimodal/stt
- Mistral usage limits: https://docs.mistral.ai/admin/billing-usage/usage-limits
- Mistral basic OCR: https://docs.mistral.ai/capabilities/document_ai/basic_ocr/
- Mistral audio transcriptions: https://docs.mistral.ai/api/endpoint/audio/transcriptions
- pypdf extract images: https://pypdf.readthedocs.io/en/latest/user/extract-images.html
- Telegram `getFile`: https://core.telegram.org/bots/api#getfile
