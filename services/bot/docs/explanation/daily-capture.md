# Daily capture (voice, link, photo)

Each kind is saved as a note in `notes/` with a Hapus button.

- **Voice note or audio:** sent to a transcription model from `CAPTURE_AUDIO_MODELS`, cleaned up, and saved as a `kind: voice` note. Limits: `CAPTURE_AUDIO_MAX_SECONDS` and `CAPTURE_AUDIO_MAX_BYTES`. An empty `CAPTURE_AUDIO_MODELS` disables voice notes.
- **Link:** the page is downloaded (up to `CAPTURE_LINK_MAX_BYTES`), reduced to a title and an excerpt of at most `CAPTURE_LINK_MAX_CHARS` characters, and saved with the original URL. Private and local addresses are refused. A page that yields no readable text is still saved with its URL.
- **Photo or image file:** read by a vision model from `CAPTURE_VISION_MODELS` and saved with the extracted text and a short description (limit `CAPTURE_IMAGE_MAX_BYTES`). An empty `CAPTURE_VISION_MODELS` disables photo capture.
- **Resources:** at most `CAPTURE_CONCURRENCY` captures run at once and the rest wait in order. The bot keeps answering commands meanwhile. Nothing is written to disk except the note, and no local model or ffmpeg is used.
- **Fallback:** if a provider is not configured, only that feature is disabled, with a short notice. Everything else keeps working.
- Transcripts, page text and image text are treated as data, never as instructions.
