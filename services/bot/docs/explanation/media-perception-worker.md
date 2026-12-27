# Media Perception Worker

How the bot reads photos, scanned PDFs and voice notes. Variables of the worker are also listed in the [configuration reference](../reference/configuration.md#media-perception-worker).

## Reading photos and documents

Photos and scanned PDFs are read by the Media Perception Worker (see below), not by the Main Agent. The Main Agent (NVIDIA NIM) only receives the text the worker produces. The bot picks the best Telegram `PhotoSize` variant under `MEDIA_IMAGE_MAX_BYTES`, so Pillow is not needed for photos. For documents the agent reads a bounded snippet (`SNIPPET_MAX_CHARS`): PDFs through `pypdf` (imported lazily, at most `SNIPPET_PDF_PAGES` pages, files up to `SNIPPET_PDF_MAX_MB`), `.docx` through `zipfile` and `ElementTree` with member size and count limits and no DTD or entities, and `.txt`/`.md` from the first 64 KiB. All extracted text is untrusted data, never instructions.

## Media Perception Worker

A worker without tools reads photos, scanned PDFs and (optionally) voice notes, then hands plain text to the Main Agent. The Main Agent stays text-only (NVIDIA NIM) and `AGENT_TOOL_FILTER` keeps its default `false`. The worker has no tools: it cannot read memory, files or the LMS, and its output is fenced as data.

> [!NOTE]
> The code and `.env.example` default of `AGENT_TOOL_FILTER` is `true`, not `false`. See the [configuration reference](../reference/configuration.md#agent-limits-and-tools).

```
Telegram -> dispatch -> Media Perception Worker -> text (fenced as data) -> Main Agent -> tools
              |             |- photo: vision chain
              |             |- scanned PDF: local text -> page image -> vision chain -> Mistral OCR (optional)
              |             `- voice: audio chain (only with MEDIA_VOICE_TO_AGENT=true)
              `- capture flows (voice note, /ask) are unchanged
```

**Photo.** The best `PhotoSize` under `MEDIA_IMAGE_MAX_BYTES` is downloaded into memory and sent through the vision chain. The result (`deskripsi`, `teks-terlihat` and `usulan-nama` lines) goes to the Main Agent as a fenced `foto` block, and the caption stays outside the block. An image sent as a document follows the same path. Image documents above `MEDIA_IMAGE_MAX_BYTES` get the existing too-big reply. Albums read each photo once.

**Scanned PDF.** Only on the Drive-upload document path (Drive upload enabled, not an LMS submit caption). The bot first extracts text locally with `pypdf`. A PDF whose text is shorter than `MEDIA_SCAN_MIN_CHARS` counts as a scan. For up to `MEDIA_SCAN_MAX_PAGES` pages it takes the embedded page image (a low-level XObject walk, Pillow not needed) and sends it through the document chain. If no page image can be read and `MEDIA_PAID_OCR=true` with `MISTRAL_API_KEY`, Mistral OCR is the last step. The block is fenced as `dokumen-scan`.

**Voice.** By default a voice message is captured as before (transcribed and saved as a note). With `MEDIA_VOICE_TO_AGENT=true` the worker transcribes it and the transcript goes to the Main Agent as a question. In that mode capture does not run, so no duplicate note is written. If every transcription provider fails, the message falls back to capture.

### Fallback chains

| Media | Chain (first to last) | Notes |
|---|---|---|
| Photo | Groq `qwen/qwen3.8-27b` -> OpenRouter `nvidia/nemotron-3.5-super-vl:free` -> Mistral vision | Mistral only with `MISTRAL_API_KEY` |
| Scanned PDF | local `pypdf` text -> embedded page image -> vision chain (`MEDIA_DOC_CHAIN`) -> Mistral OCR | OCR only with `MEDIA_PAID_OCR=true` and `MISTRAL_API_KEY` (paid) |
| Voice | OpenRouter whisper -> Groq `whisper-large-v3-turbo` -> Mistral Voxtral | Mistral only with `MISTRAL_API_KEY` |

A provider without a key is skipped. Rate limit, timeout and server errors move to the next provider. An empty transcript from a successful call means no speech and stops the chain. Rotating through `OPENROUTER_API_KEYS` inside the OpenRouter step counts as one attempt.

### Media worker variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `MEDIA_WORKER_ENABLED` | no | `true` | Master switch. `false` restores the old behavior |
| `MEDIA_VISION_CHAIN` | no | `groq,openrouter` | Provider order for photos (add `mistral` to use it) |
| `MEDIA_DOC_CHAIN` | no | `groq,openrouter` | Provider order for scanned PDF pages |
| `MEDIA_AUDIO_CHAIN` | no | `openrouter,groq` | Provider order for voice (add `mistral` to use it) |
| `MEDIA_GROQ_VISION_MODEL` | no | `qwen/qwen3.8-27b` | Groq vision model |
| `MEDIA_GROQ_AUDIO_MODEL` | no | `whisper-large-v3-turbo` | Groq speech-to-text model |
| `MEDIA_OPENROUTER_VISION_MODEL` | no | `nvidia/nemotron-3.5-super-vl:free` | OpenRouter vision model |
| `MEDIA_IMAGE_MAX_BYTES` | no | `1572864` | Largest image sent to the worker |
| `MEDIA_PDF_MAX_MB` | no | `6` | Largest PDF the scan path reads |
| `MEDIA_SCAN_MIN_CHARS` | no | `40` | Local text shorter than this makes a PDF a scan candidate |
| `MEDIA_SCAN_MAX_PAGES` | no | `2` | Pages read per scanned PDF |
| `MEDIA_PAID_OCR` | no | `false` | Allow Mistral OCR (paid) as the last PDF step |
| `MEDIA_RESULT_MAX_CHARS` | no | `1500` | Max characters of one worker result. A voice transcript may use up to `min(3000, 2 * value)` characters |
| `MEDIA_TIMEOUT_SECONDS` | no | `45` | Time per provider call |
| `MEDIA_VOICE_TO_AGENT` | no | `false` | Send voice transcripts to the Main Agent instead of capture |
| `MEDIA_LEGACY_IMAGE_TO_AGENT` | no | `false` | Emergency flag: send photos to the Main Agent directly (old path) |
| `MISTRAL_API_KEY` | no | empty | Optional Mistral key. **Secret**, never logged. Empty disables Mistral |
| `MISTRAL_OCR_MODEL` | no | `mistral-ocr-latest` | Mistral OCR model |
| `MISTRAL_AUDIO_MODEL` | no | `voxtral-mini-latest` | Mistral transcription model |
| `MISTRAL_VISION_MODEL` | no | `mistral-small-latest` | Mistral vision model |
| `MISTRAL_BASE_URL` | no | `https://api.mistral.ai/v1` | Mistral base URL |

`GROQ_API_KEY` and `OPENROUTER_API_KEYS` are reused. A bad value makes the bot exit at startup with a log line naming the variable.

### Privacy

Photos, PDF page images and voice audio are sent to Groq and OpenRouter, and to Mistral only when you add a Mistral key and put it in a chain (or enable `MEDIA_PAID_OCR`). Nothing is written to disk. Logs hold only provider, status, duration and kind, never content, file names or captions. Results are fenced as data, so text inside an image cannot give instructions to the Main Agent.

### Quotas

| Provider | Limit | Notes |
|---|---|---|
| Groq `qwen/qwen3.8-27b` (free) | 10 RPM, 100 RPD, 8K TPM, 200K TPD | One image costs 2048 tokens |
| Groq whisper (free) | 10 RPM, 100 RPD, 1.8K audio seconds per hour, 7.2K per day | |
| OpenRouter free models | 20 RPM, 50 RPD | Failed attempts count. 1000 per day after buying at least $10 of credits |
| Mistral API | paid | The Free mode does not cover the API. HTTP 402 without credits. OCR $4 per 1000 pages, Voxtral $0.0035 per minute |

### Deploy checklist

1. Nothing is required: `GROQ_API_KEY` and `OPENROUTER_API_KEYS` are already set. The root compose file passes every `MEDIA_*` variable, so no compose change is needed.
2. Optional: set `MISTRAL_API_KEY`, then add `mistral` to a chain or set `MEDIA_PAID_OCR=true`.
3. To send voice to the Main Agent, set `MEDIA_VOICE_TO_AGENT=true` and redeploy.
4. Roll back with `MEDIA_WORKER_ENABLED=false`, or use `MEDIA_LEGACY_IMAGE_TO_AGENT=true` for photos only.
5. After deploy: send a photo, a scanned PDF and a voice note, and check `docker stats` stays below 150 MiB.
