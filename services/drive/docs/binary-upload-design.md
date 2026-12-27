# Binary upload design (`PUT|POST /upload`)

## Goals

Let `gerbang-bot` store Telegram attachments (photos, PDFs, office documents) in the Drive without a writable mount in the bot container. Reuse the existing write safety rules and Bearer auth, keep memory flat (container limit 200 MB, `/tmp` tmpfs 16 MB), add no database and no new MCP tool.

## Decisions

| Decision | Choice | Trade-off |
|---|---|---|
| Transport | Plain HTTP route, not an MCP tool | MCP tool arguments are JSON, so a binary file would need base64 (+33% size, whole file in memory). A route needs no new dependency and leaves the 10/15 tool lists untouched. |
| Body format | Raw body, not multipart | Starlette's `request.form()` spools uploaded files to temporary storage and needs a parser dependency. A raw body streams straight into the destination folder and needs only `path` in the query. Cost: no filename or content type from the client, which we do not trust anyway. |
| Temp file | Hidden `.drive-mcp-<hex>.tmp` in the destination folder | Same filesystem, so the final `link`/`replace` is atomic. `/tmp` is a 16 MB tmpfs and would break a 20 MB upload. Cost: a crash can leave a hidden temp file (same as the existing write tools). |
| Streaming | `request.stream()`, 64 KiB slices, sha256 computed on the fly | Body never held in memory. Size is checked from `Content-Length` before reading and re-counted while streaming, so chunked bodies are also capped. Blocking calls (open, write, fsync, link) run in `asyncio.to_thread`. |
| Lock scope | `DriveWriter._lock` only for folder creation and for claiming the final name | Holding it during the transfer would let one slow upload block every write tool. Race safety comes from `O_EXCL` temp names and no-clobber `link`, not from the lock. |
| Name collision | Default `rename` (`x-2.pdf`, `x-3.pdf`), `overwrite` only when asked, `reject` optional | Matches the requirement "never overwrite by default". Taking a name uses `link` (fails with EEXIST) so parallel uploads of one name all survive. Folders and symlinks count as taken. After 1000 attempts: 409 `conflict_exhausted`. |
| Disabled mode | Route stays registered, returns 403 `upload_disabled` after auth | A missing route would fall through to the MCP mount and give a confusing 404. A 403 with a message tells the bot what to set. No filesystem access happens in this mode. |
| Content checks | Extension allowlist (separate from `DRIVE_WRITE_EXTENSIONS`) plus magic bytes | See limits below. Client `Content-Type` is ignored. |
| Host allowlist | Route sits outside the MCP transport-security allowlist | The bot calls `drive-mcp:8000`. Bearer auth still applies. The MCP allowlist is not weakened. |
| Error codes | 400 bad input and path, 415 extension and content mismatch, 403 protected/symlink/disabled, 409 conflict, 413 size | Distinct codes let the bot react (e.g. tell the user the file is too large). |

## Sniffing limits

Magic bytes only catch a wrong name or the wrong format. They do not prove the file is safe. DOCX/XLSX/PPTX are checked for the ZIP signature only (no archive parsing, so ZIP bombs and macros are not detected). PDFs can carry active content. Text files are only checked for NUL bytes. Extensions an admin adds beyond the defaults are accepted without sniffing. Files are stored, not served, by this service; the OWASP guidance on CDR/antivirus is out of scope here.

## Threat model

- **Path traversal / symlink escape**: path parts validated by the writer rules, directories walked with `dir_fd` + `O_NOFOLLOW`; symlink anywhere gives 403.
- **Overwriting protected data**: `_lms`, `*.db` and sidecars, state DB and `DRIVE_PROTECTED_PATHS` refused, checked again on the final (renamed) name.
- **Disk or memory exhaustion**: size cap with early 413, streamed counting, flat memory, temp file removed on every failure, cancellation or client disconnect.
- **Extension tricks**: allowlist on the last extension, case-insensitive, `a.pdf.exe` and extensionless names refused, NUL and control characters refused.
- **Unauthenticated use**: same Bearer middleware as MCP. One token grants read and write, so keep it secret.
- **Log injection**: client path is `repr`-escaped and truncated in audit lines; content and token are never logged.
- **Not covered**: malware inside permitted formats, proxy-level limits in front of the service, a hostile process with direct write access to the Drive.

## Sources

Exa was not available in this environment, so the official documentation below was fetched directly with web_fetch instead.

- Starlette, Requests (streaming body, `UploadFile` spooling): https://starlette.dev/requests/
- OWASP, File Upload Cheat Sheet (extension allowlist, do not trust Content-Type, signature checks, size limit, filename safety): https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html
- Telegram Bot API, `File` / `getFile` (20 MB download limit): https://core.telegram.org/bots/api#getfile

The MCP specification was not fetched and is not cited.
