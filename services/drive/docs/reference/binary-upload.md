# Binary upload (`/upload`)

A plain HTTP route (not an MCP tool, so the tool list stays at 11 or 16) that lets `gerbang-bot` store Telegram attachments (photos, PDFs, documents) in the Drive without a write mount in the bot container. The design and the reasons for the decisions are in [binary-upload-design.md](../binary-upload-design.md).

The route is only served when `DRIVE_WRITE_ENABLED=true`. See [Enable write mode](../guides/enable-write-mode.md).

## Contract

- **URL**: `PUT /upload` or `POST /upload` (equivalent). Other methods are answered with 405.
- **Header**: `Authorization: Bearer <DRIVE_MCP_TOKEN>` (the same token as MCP, checked by the same middleware; a missing or wrong token gives 401). The client `Content-Type` is ignored.
- **Body**: raw file bytes (not multipart). The content is streamed to disk in 64 KiB chunks.
- **Query**:

| Parameter | Required | Meaning |
|---|---|---|
| `path` | yes | Relative path including the file name, for example `inbox/telegram/foto.jpg`. A leading `/` means the Drive root. Parent folders are created automatically (mode 0775), new files get mode 0664 |
| `on_conflict` | no | `rename` (default), `overwrite`, or `reject` |
| `overwrite` | no | `true` = alias for `on_conflict=overwrite`. If it contradicts `on_conflict` the result is 400 |

- **Success**: `201` with JSON
  ```json
  {"status": "created", "path": "inbox/telegram/foto-2.jpg", "requested_path": "inbox/telegram/foto.jpg",
   "name": "foto-2.jpg", "requested_name": "foto.jpg", "size": 48213,
   "sha256": "<hex>", "content_type_detected": "image/jpeg"}
  ```
  `status` is `created`, `renamed` (the name got a suffix), or `overwritten`. Always use the `path` from the response as the final location. `content_type_detected` is only present when the extension has a magic byte rule (it is absent for `.txt`, `.md`, `.csv`).
- **Error**: JSON `{"error": "<code>", "message": "<safe text>"}`:

| HTTP | `error` | Cause |
|---|---|---|
| 400 | `bad_request` | Empty `path`, wrong or contradicting parameters, invalid `Content-Length` |
| 400 | `bad_path` | Invalid path or name: `..`, NUL, hidden name (`.x`), too long or too deep, a file used as a folder |
| 400 | `empty_body` | Empty body |
| 401 | `unauthorized` | Token missing or wrong (from the middleware) |
| 403 | `protected_path` | `courses/_lms`, `*.db`/`*.sqlite*` (and sidecars), `STATE_DB`, `DRIVE_PROTECTED_PATHS` |
| 403 | `symlink_not_allowed` | A symlink in the path or on the target that would be overwritten |
| 403 | `upload_disabled` | `DRIVE_WRITE_ENABLED` is not `true` |
| 405 | | Method other than PUT/POST |
| 409 | `conflict` | `on_conflict=reject` and the name already exists |
| 409 | `conflict_exhausted` | No free name after 1000 attempts |
| 413 | `too_large` | Exceeds `DRIVE_UPLOAD_MAX_MB` (checked from `Content-Length` before the body is read, and counted again while streaming for chunked bodies) |
| 415 | `extension_not_allowed` | Extension not in `DRIVE_UPLOAD_EXTENSIONS` (including no extension and `a.pdf.exe`) |
| 415 | `content_mismatch` | The first bytes do not match the extension, or a text file contains a NUL byte |
| 500 | `internal_error` | Unexpected failure (details only in the server log) |

Validation order: auth, write mode, parameters, path and name, protection, extension, `Content-Length`, then the body. A clearly wrong path is rejected before the body is read. One exception: symlinks and magic bytes are only detected after the first chunk of the body.

## Limits and checks

- **Size**: `DRIVE_UPLOAD_MAX_MB` (default 20).
- **Extensions** (`DRIVE_UPLOAD_EXTENSIONS`): `.jpg .jpeg .png .webp .heic .gif .pdf .docx .xlsx .pptx .doc .xls .ppt .txt .md .csv`. Extra extensions added by the admin that have no magic byte rule are accepted without a content check.
- **Magic bytes** (first 16 bytes): JPEG `FF D8 FF`; PNG `89 50 4E 47 0D 0A 1A 0A`; GIF `GIF87a`/`GIF89a`; WebP `RIFF....WEBP`; HEIC `....ftyp` + brand heic/heix/hevc/heim/heis/mif1/msf1/heif; PDF `%PDF-`; DOCX/XLSX/PPTX `PK\x03\x04`; DOC/XLS/PPT `D0 CF 11 E0 A1 B1 1A E1`; TXT/MD/CSV: rejected when there is a NUL byte in any chunk. Honest note: DOCX/XLSX/PPTX only get their ZIP signature checked, the archive is not parsed. The check prevents mislabeled files, it does not guarantee a file is safe (a PDF can still contain active content).

## Name conflicts

- `rename` (default): the old file is never touched. The name gets a suffix `-2`, `-3`, and so on (`foto.jpg` becomes `foto-2.jpg`). A name already used by a folder or a symlink counts as taken. Safe against parallel uploads (the name is claimed with `link`, without overwriting).
- `overwrite` (only when requested): replaces a regular file atomically and keeps the old mode. Folders and symlinks are never overwritten.
- `reject`: 409 when the name already exists.

## Security

- The same path rules as the write tools: no `..`, no symlink in any component (the path is opened with `dir_fd` + `O_NOFOLLOW`), hidden names are rejected, `_lms` and databases are protected (also on the final name after a rename).
- The temp file `.drive-mcp-<hex>.tmp` is created in the target folder (not in `/tmp`, which is only a 16 MB tmpfs), fsynced, then linked atomically. It is removed on failure, cancellation, or client disconnect.
- The process lock is only held briefly (creating folders and claiming the name), not during the body transfer.
- Every successful or rejected upload writes one `bridge.audit` line: `upload status=created path=... requested=... size=... sha256=...` or `upload status=rejected code=... path=... size=...`. The path is passed through `repr` (anti log injection). File content and the token are never logged.
- `/upload` is outside the Host allowlist of the MCP transport, so the Host `drive-mcp:8000` is accepted. The MCP allowlist is unchanged. Authentication is still required.

## Calling it from the bot

```bash
curl -X PUT --data-binary @foto.jpg -H "Authorization: Bearer $TOKEN" \
  "http://drive-mcp:8000/upload?path=inbox/telegram/foto.jpg"
```

- **Internal** (recommended): `http://drive-mcp:8000`, using the compose service name `drive-mcp` on the shared docker network (`coolify` or `<hindsight-network>`). On Coolify the container name often gets a random suffix. If the service name does not resolve from the bot container, use the real container name (`docker ps`).
- **Public**: `https://drive-mcp.example.com/upload` with the same token.
- An upload of up to 20 MB through the Traefik/Coolify proxy may hit a body limit or a proxy timeout. This has not been tested in production. Check after deploy with a file close to 20 MB.
- The bot downloads the Telegram file (max 20 MB through `getFile`) and then forwards it to `/upload`.

## Interaction with auto-ingest

Ingest is unchanged. A `.md`/`.txt`/`.pdf`/`.docx` file uploaded to an ingested folder is picked up by the watcher or the scan like a file from FileBrowser. Images and other types are only stored, not ingested. An upload to `dokumen/` is not ingested (the folder rules are unchanged). See [Auto-ingest rules](auto-ingest.md).

Back to the [documentation index](../README.md).
