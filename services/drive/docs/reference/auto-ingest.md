# Auto-ingest rules

The auto-ingest watcher monitors `/drive` and sends documents to the Hindsight Memory Bank (API v1.4.0). A document deleted from the Drive is also deleted from Hindsight. These rules were checked against `app/mapping.py` and `app/config.py`.

| Folder in the Drive | Hindsight bank | Tags |
|---|---|---|
| `notes/**` | `notes` | `["drive", "notes"]` |
| `courses/_lms/**` (only this) | `courses` | `["drive", "courses"]` |
| `projects/<bank>/**` | `<bank>` if it is in the allowlist (`wiki-beta`, `quiz-gamma`, `app-delta`, `app-alpha`) | `["drive", "<bank>"]` |
| `courses/<file>`, `courses/_materi/**`, `courses/datamining/**`, and any other `courses` subfolder | not ingested | |
| `dokumen/**` and other folders | not ingested | |

- Formats: `.md`, `.txt`, `.pdf`, `.docx`.
- `INGEST_EXCLUDE_PATHS` (optional, a comma-separated list of relative path prefixes, for example `notes/drafts,projects/app-alpha/archive`) excludes files or folders from all the rules above. The input is normalized (spaces trimmed, leading and trailing slashes removed, double slashes collapsed, empty entries ignored; an entry containing `..` or NUL makes the server fail to start). Matching is per path segment and case-sensitive: `notes/drafts` excludes `notes/drafts/a.md` but not `notes/drafts-old/a.md`.
- A folder that is not ingested is not scanned by the watcher or the periodic scan, but it stays normal for `list_directory`, `read_file`, `search_files`, upload, write and preview, and through FileBrowser. Only auto-ingest into Hindsight skips it.
- `trigger_ingest` on an excluded path queues nothing and explains in `note` that the path is not an ingest target (or is excluded by `INGEST_EXCLUDE_PATHS`).
- The bank `personal` is never a target, even if it is put in the allowlist. The tag `seed` is never used.
- `document_id = "drive:" + rel_path`, for example `drive:notes/kuliah.md`. Retain uses `async: true` and `update_mode: replace`.

## Per-file flow

1. A watchdog event, the periodic scan (60 seconds), or `trigger_ingest` marks the file `pending`.
2. The worker waits for the 30-second debounce. If the size or mtime changed since it was queued, the file is considered not yet stable and waits another 30 seconds.
3. The SHA-256 hash of the content is compared with the hash that was last sent. If they are equal, there is no API call.
4. The text is extracted, then sent through `POST /v1/default/banks/{bank}/memories`.
5. The queue is processed serially (one file at a time) with a pause of `INGEST_REQUEST_INTERVAL_SECONDS` (default 5 seconds) between API calls.
6. If Hindsight answers 429, 5xx, or a network error occurs, the request is retried with exponential backoff (2, 4, 8, ... seconds, max 120 seconds, honoring `Retry-After`). If all attempts fail, the file is marked `error` and retried after `INGEST_ERROR_RETRY_SECONDS`. A rejected payload (400/413/422) is not retried until the file changes.

## Delete sync

If a file that was ingested disappears (deleted, moved outside the mapped folders, or renamed), the worker calls `DELETE /v1/default/banks/{bank}/documents/{URL-encoded document_id}` after the debounce, then removes its row from SQLite. The deletion is also debounced. So an editor's "atomic save" (delete then rewrite with the same content) does not trigger an API call.

## Changing the rules

A rule change does not delete anything. A file that STILL exists at its recorded path but is no longer a target (because the mapping rules changed or the path is now in `INGEST_EXCLUDE_PATHS`) is left alone: it is not queued, not re-sent, and its document in Hindsight is not deleted. Its row in `bridge.db` stays (the schema and statuses are unchanged). Delete sync only applies when the file is really gone from its recorded path, including being moved to a folder that is not ingested (for example `notes/x.md` to `dokumen/x.md`).

Cleaning up old documents (for example from `courses/_materi/**` and `courses/datamining/**` that were ingested before this rule) is done separately and manually, for example `DELETE /v1/default/banks/courses/documents/{URL-encoded document_id}` to Hindsight (`document_id` = `drive:` + relative path). Their old rows in `bridge.db` are not cleaned automatically. A file deleted from the Drive later still triggers delete sync as usual.

Side effect: `gerbang-bot` lists courses from the `bridge.db` rows. A new course folder in `courses/` no longer produces an ingest row, so it does not appear automatically in the bot's `/matkul` picker.

Safeguard: if `/drive` is empty or missing (for example a failed mount), the scan is skipped so no mass deletion happens.

## Related settings

See the ingest group in the [configuration reference](configuration.md#auto-ingest-and-hindsight).

Back to the [documentation index](../README.md).
