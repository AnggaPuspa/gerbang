# Tasks: Media Perception Worker

- [x] 1. Core: `app/media/` config, prompts, result, chain, vision providers, Mistral vision, service, tests
- [x] 2. Integration: photo and image document flow, scanned PDF (`pdf_images`, `pdf_scan`, Mistral OCR), `main._setup_media`, tests
- [x] 3. Voice: audio providers, `voice_via_worker`, routing flag, tests
- [x] 4. README, `.env.example`, this spec
- [ ] 5. Manual: real Groq, OpenRouter and Mistral calls with a photo, a scanned PDF and a voice note
- [ ] 6. Manual: real Telegram files (photo, image document, scanned PDF, voice)
- [ ] 7. Manual: `docker stats` on the VPS while reading a scanned PDF (target below 150 MiB)
- [ ] 8. Manual: `docker build` and Coolify deploy
- [ ] 9. Manual: confirm the Mistral transcription response field `text`
