# MCP tools (read and LMS)

The read tools are always registered. The five [write tools](write-tools.md) are only registered when `DRIVE_WRITE_ENABLED=true`. The [live LMS tools](#live-lms-tools-read-only) are only registered when `LMS_LIVE_ENABLED=true` and `LMS_WS_TOKEN` is set.

## Drive tools

| Tool | Purpose |
|---|---|
| `list_files(path="", recursive=False, limit=200)` | List files and folders (max 1000 entries) |
| `get_file_info(path)` | File or folder metadata plus its ingest status |
| `read_file(path, offset=0, max_chars=20000)` | File text: UTF-8 for text, code, JSON and YAML, extraction for PDF and DOCX. Use `next_offset` for the next page |
| `search_files(query, path="", content=False, limit=50)` | Search by name. With `content=True` it also searches the content of text files (up to 2 MB per file). PDF and DOCX files are only matched by name |
| `ingest_status()` | Counts of synced, pending, error and deleting files, last sync and scan times, per-bank breakdown, latest errors |
| `trigger_ingest(path="")` | Put eligible files back in the queue. A file whose hash is unchanged is skipped without calling Hindsight |
| `create_preview_link(path)` | Signed temporary preview link for one file (see [File preview](file-preview.md)). Not in the tool list when `PREVIEW_ENABLED=false` |

The existing MCP tools are unchanged. The tool count is now 11 in read mode and 16 in write mode (previously 10 and 15).

## LMS tools (read-only)

These tools read `courses/_lms/snapshot.json`, which the `gerbang-bot` bot writes after every LMS sync. They use the same safe path layer as the other tools. All of them are marked `read_only`. Times are in WITA (Asia/Makassar).

| Tool | Purpose |
|---|---|
| `lms_jadwal(hari="hari ini")` | Class schedule. `hari` is `hari ini` (today), `besok` (tomorrow), `minggu` or `minggu ini` (the whole week), or a day name `senin`..`sabtu`. For Sunday write `hari minggu` |
| `lms_tugas(filter="pending", limit=50)` | Assignments not yet submitted, sorted by deadline. `pending` = deadline not yet passed, `semua` = includes those already past |
| `lms_cari_materi(q, limit=20)` | Search material metadata (name, file name, course, chapter). All words must match, ignoring case and accents. It does not return file content |
| `lms_status()` | Whether a snapshot exists, its age, the data counts, and the stale status |

Every answer has a `status`: `ok`, `stale`, `missing`, `corrupt`, `unsupported` (schema_version is not 1), `unreadable`, or `invalid` (bad arguments). Except for `ok` and `stale`, the answer contains only a `message` written in Indonesian, with no protocol error. The snapshot has no timestamp inside the file, so staleness is judged from the file mtime. The bot touches the file on every sync (default 60 minutes), and the server marks `stale: true` when it is older than 3 hours. The data is still returned together with a warning. Unknown fields are ignored.

`snapshot.json` is not ingested into Hindsight (only `.md`, `.txt`, `.pdf` and `.docx` are). The full schema is in `.kiro/specs/lms-integration/design.md` of the `gerbang-bot` repo.

## Live LMS tools (read-only)

These tools call Moodle directly (no snapshot). They exist only when `LMS_LIVE_ENABLED=true` and `LMS_WS_TOKEN` is set, and `lms_nilai` additionally needs `LMS_GRADES_ENABLED=true`. With live on and grades off the tool count is 16 (21 in write mode). With grades on it is 17 (22 in write mode). Times are in WITA (Asia/Makassar). Setup is in [Configuration](configuration.md#live-lms-tools), the design in [Live LMS tools](../explanation/lms-live-tools.md).

| Tool | Purpose |
|---|---|
| `lms_tugas_detail(query="", choice=0, lampiran="")` | One assignment: instructions in `<isi-tugas>`, deadline, submission status (status only), and the text of up to `LMS_LIVE_MAX_ATTACH` PDF, DOCX, TXT or MD attachments in `<isi-lampiran>`. Scans, images and oversize files get a short note and the LMS page link. An empty `query` lists upcoming assignments |
| `lms_baca_materi(query, choice=0)` | Text of one course material in `<isi-materi>`. Files under `courses/_materi/` on the Drive are preferred (read through the safe path layer). Otherwise the file is downloaded from the LMS into memory |
| `lms_materi_baru(days=7, course="")` | New or changed materials, newest first. `days` must be 1 to 60. Metadata and LMS page links only |
| `lms_pengumuman(course="")` | Latest announcements from the news forums, cleaned and capped, each in `<isi-pengumuman>` |
| `lms_quiz(course="")` | Quizzes that are open or upcoming, with open and close times. No attempts or answers. In `<isi-quiz>` |
| `lms_nilai(course="")` | Grade items per course (no user ids), in `<isi-nilai>`. Sensitive. Only with `LMS_GRADES_ENABLED=true` |

**Choices.** The server keeps no state. When several assignments or materials match, the answer has `status: "ambiguous"` and a numbered `choices` list, and nothing is read. Call again with the **same `query`** and `choice` set to the number.

**Annotations.** Every live tool is marked `readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true` and `openWorldHint=true`. The tools never change anything, and `openWorldHint` is true because they talk to an external system (the LMS), unlike the Drive tools. The MCP specification says clients must treat annotations as untrusted unless the server is trusted, so they are hints for the UI and not a security control. The real controls are the read-only function allowlist and the other measures in [Live LMS tools](../explanation/lms-live-tools.md).

**Errors.** Failures become a tool error with an Indonesian message and no internal detail: an invalid or expired token asks the owner to renew it, and any network or server problem says the LMS cannot be reached.

## Access rules

- All paths are relative to the Drive root. `/notes` is the same as `notes`.
- `..`, NUL bytes, and symlinks that point outside `/drive` are rejected.
- Dotfiles, dot-folders and `lost+found` are always hidden and answered with "not found".
- `dokumen/` can be read through MCP but is not auto-ingested.
- Without `DRIVE_WRITE_ENABLED=true`, no tool writes to `/drive` (the write tools are not even registered), and the `/upload` endpoint answers 403 without touching the disk.

## Connecting a client

See [Connect MCP clients](../guides/connect-clients.md), including the optional `autoApprove` list for the LMS tools.

Back to the [documentation index](../README.md).
