# File preview (`create_preview_link` and `/p/`)

The `create_preview_link` tool creates a temporary HTTPS link that opens one file in a web viewer. The bot `gerbang-bot` uses it as the "Open" Web App button in Telegram. The design, threat model and sources are in [file-preview-design.md](../file-preview-design.md). The existing MCP tools are unchanged.

## Tool contract

- Name: `create_preview_link`
- Arguments: `path` (string, required), relative to the Drive root, for example `dokumen/laporan.pdf`
- Marked `read_only_hint=false` because it creates a read capability for anyone who holds the link.

Successful response:

```json
{
  "ok": true,
  "url": "https://drive-mcp.example.com/p/<token>",
  "type": "pdf",
  "filename": "laporan.pdf",
  "size": 123456,
  "extension": ".pdf",
  "expires_at": "2026-01-01T10:30:00Z",
  "expires_in_seconds": 1800
}
```

`type` is one of `pdf`, `markdown`, `image`, `text`, `csv`, `docx`, `xlsx`. `expires_at` is in UTC (`Z`). `expires_in_seconds` always equals `PREVIEW_TTL_MINUTES` x 60. The bot only needs `url`, `filename` and `expires_at`.

## Supported extensions

`.pdf .md .png .jpg .jpeg .webp .gif .svg .txt .json .yaml .yml .py .ts .js .sql .log .csv .docx .xlsx`

`.pptx`, `*.db` and other extensions are rejected. Files that start with a dot, folders, symlinks, non-regular files, protected paths, and the internal database (`bridge.db`) are also rejected.

## ToolError messages

Exact text (English, the same as the other Drive tools):

| Case | Message |
|---|---|
| Unsupported extension | `File type .pptx cannot be previewed. Supported: .pdf, .md, .png, .jpg, .jpeg, .webp, .gif, .svg, .txt, .json, .yaml, .yml, .py, .ts, .js, .sql, .log, .csv, .docx, .xlsx` (without an extension: `File type (no extension) cannot be previewed. ...`) |
| Folder | `The path is a directory, not a file.` |
| Symlink | `Symbolic links cannot be previewed.` |
| Not a regular file | `Only regular files can be previewed.` |
| Internal database | `Internal database files cannot be previewed.` |
| Protected path | `This path is protected and cannot be previewed.` |
| Too large | `File is too large for preview (<size> bytes, limit <limit> bytes).` |
| Missing | `path not found: <path>` |
| Path outside root | `path traversal ('..') is not allowed` |

## Public `/p/` routes

No Bearer header. Authorization is only the token in the path.

| Route | Purpose |
|---|---|
| `GET /p/<token>` | HTML viewer page |
| `GET`/`HEAD /p/<token>/raw` | File bytes with `Range` support (`?download=1` for a download) |
| `GET /p/static/*` | Viewer assets (libraries are vendored, no third-party CDN) |

Status codes and texts (text/plain for `/raw`, a simple HTML page for the viewer). The texts are Indonesian, exactly as the app sends them. English meaning in the last column.

| Status | When | Text | Meaning |
|---|---|---|---|
| 401 | Token malformed, wrong signature, or expired (not distinguished) | `Link pratinjau sudah kedaluwarsa. Minta ulang di chat Telegram.` | The preview link has expired. Ask again in the Telegram chat. |
| 403 | Type not allowed, protected path, symlink, not a regular file | `File ini tidak dapat dipratinjau.` | This file cannot be previewed. |
| 404 | The file no longer exists, or another route under `/p/` | `File tidak ditemukan.` | File not found. |
| 413 | The file grew beyond the limit after the link was created | `File terlalu besar untuk dipratinjau.` | The file is too large to preview. |
| 405 | Method other than GET/HEAD | no body, header `Allow: GET, HEAD` | |

The token is valid for `PREVIEW_TTL_MINUTES` (default 30 minutes, max 1440), is bound to one path, and has no grace period after expiry. A token cannot be revoked early (there is no database). Change `PREVIEW_SIGNING_KEY` to invalidate all links at once.

Range: a single `bytes` range (`a-b`, `a-`, `-n`) is answered with 206. A range outside the file size is answered with 416 and `Content-Range: bytes */<size>`. Several ranges in one header are ignored and answered with 200 and the whole file. `If-Range` is supported with ETag or `Last-Modified`.

## Security

- Token: `base64url(payload).base64url(HMAC-SHA256)`. The payload holds the canonical path, the expiry time, and a nonce. It is compared with `hmac.compare_digest`.
- Key: `PREVIEW_SIGNING_KEY` when set, otherwise an HMAC subkey of `DRIVE_MCP_TOKEN` (the Bearer token is not used raw).
- Every request reopens the file without following symlinks (`O_NOFOLLOW`, `dir_fd`), so a file replaced by a symlink or deleted after the link was issued is still refused (403/404).
- Files are served with a fixed `Content-Type` from the extension table, `X-Content-Type-Options: nosniff`, `Cache-Control: private, no-store`, `Referrer-Policy: no-referrer`. `/raw` uses the CSP `sandbox; default-src 'none'`, so an SVG opened directly does not run scripts.
- The viewer uses a CSP with a nonce, `frame-ancestors` limited to the Telegram domain, and no inline script. File content is sanitized (DOMPurify) and SVG is only shown through `<img>`.
- Anyone who holds the link can read that file until it expires. Do not share links.

## Deploy notes

- Route the whole drive host through your proxy (see the [Traefik example](../../../../deploy/compose.traefik.example.yml)), so `/p/` is already routed. There is no extra rule.
- Set `DRIVE_PUBLIC_BASE_URL` in `.env` to the public https URL (compose passes it to the service as `PUBLIC_BASE_URL`). The compose default is `http://localhost:8001`.
- Set `PREVIEW_SIGNING_KEY` (min 24 characters, for example `python -c "import secrets; print(secrets.token_urlsafe(32))"`) so the key is separate from the Bearer token. Without it the key is derived from `DRIVE_MCP_TOKEN`.
- The uvicorn access log is filtered: the token part of `/p/<token>` and `/p/<token>/raw` is written as `/p/[redacted]`. If your reverse proxy keeps an access log, the token is still recorded there. Turn it off or redact the `/p/` path in the proxy if needed.
- The viewer assets are inside the image (`app/static`, about 6 MB). Rebuild the image after deploy.

## Not verified

- The real Telegram WebView (iOS and Android; Desktop too).
- A real reverse proxy (the `/p/` route, headers, Range through the proxy).
- `docker build` (there is no Docker in the development sandbox).
- Firefox and Safari. The smoke test only used headless Chromium.

Back to the [documentation index](../README.md).
