# Write tools (optional, off by default)

The write tools are only registered when `DRIVE_WRITE_ENABLED=true`. When write mode is off, the tool list stays at the 11 read tools (including `create_preview_link`) and a call to a write tool is answered with "unknown tool". The reason: clients do not offer actions that are certain to fail, and a deployment that is still read-only gets no new attack surface. Once write mode is on, the same Bearer token allows reading, writing and deleting, so keep the token secret.

To turn write mode on, follow [Enable write mode](../guides/enable-write-mode.md).

| Tool | Purpose | Hint |
|---|---|---|
| `write_file(path, content, overwrite=False)` | Create a new text or Markdown file. Parent folders are created automatically. Refuses when the file already exists, unless `overwrite=true` (replaces the whole content). Status `created` or `overwritten` | destructive, idempotent |
| `append_file(path, content, create_if_missing=False, ensure_newline=True)` | Add text at the end of a file. The old text stays. Status `appended` (or `created`) | non-destructive, not idempotent |
| `create_folder(path)` | Create a folder and its parents. Status `created` or `exists` | non-destructive, idempotent |
| `move_path(source, destination, overwrite=False)` | Move or rename a file or folder (all file types). Refuses when the destination exists. `overwrite=true` only replaces a file with a file, never a folder. Status `moved` | destructive |
| `delete_path(path)` | Delete ONE file or ONE empty folder. A non-empty folder (including one that holds hidden files) is refused. There is no recursive delete and no trash. Status `deleted` | destructive |

All tools are marked `read_only_hint=false`, `open_world_hint=false`. Responses contain `status`, the final `path`, and `size` (for files). `move_path` also contains `from`. Each tool description states its safety semantics so clients can ask for confirmation.

## Write safety rules

- **Containment without a TOCTOU gap**: the path is split and validated, then opened component by component with `openat` (`dir_fd` + `O_NOFOLLOW`). There is no gap between check and use, so a symlink slipped in by another process cannot redirect the write outside `/drive`. Symlinks are rejected anywhere in a write path (folders and the target file). `..` and NUL are rejected. `/etc/x.txt` means `<drive>/etc/x.txt`, not `/etc`.
- **Atomic write**: the content is written to a hidden temp file `.drive-mcp-<hex>.tmp` in the same folder (`O_CREAT|O_EXCL|O_NOFOLLOW`), `fsync`ed, then `link`ed (no overwrite, cannot win a race against another writer) or `rename`d (explicit overwrite). The temp file is removed on failure. Readers and the watcher never see a half-written file, and names that start with a dot are ignored by the watcher.
- **Protected areas** (rejected for write, overwrite, move and delete, including as a destination; compared case-insensitively):
  - `courses/_lms/` (the snapshot and documents written by the `gerbang-bot` bot)
  - all `*.db`, `*.sqlite`, `*.sqlite3` files and their `-wal`, `-shm`, `-journal` sidecars anywhere, plus `STATE_DB` when it is inside the Drive
  - extra paths from `DRIVE_PROTECTED_PATHS`
  - a folder that CONTAINS a protected area cannot be moved or deleted (for example `courses`), but it can still receive new files.
- **Names**: dotfiles and `lost+found` cannot be created (same as being invisible). Rejected: control characters and invisible characters (including U+202E), names that start or end with a space, names that end with a dot, more than 255 bytes per component, more than 16 levels or 1024 characters per path. The separator `\` is treated as `/`.
- **Write extensions**: the default is `.md` and `.txt`, the text that is also ingested. Other text formats (for example `.json`, `.csv`) can be added through `DRIVE_WRITE_EXTENSIONS`. PDF and DOCX cannot be written because they need binary content, but they can be moved and deleted.
- **Size limits**: `DRIVE_WRITE_MAX_MB` (default 1) per write, counted in UTF-8 bytes. `DRIVE_WRITE_MAX_FILE_MB` (default 5) for the final file size after an append. Content is held once in memory (max 1 MB) and append does not re-read the file, so RAM stays low.
- **File mode**: new files are `0664` and new folders `0775` (independent of umask), so FileBrowser Quantum (uid 1000) can still manage them. Overwriting a file keeps its old mode.
- **Audit log**: every change writes one `bridge.audit` log line (tool, status, path, size; no file content).
- The move and delete tools apply to all file types. The extension list only limits new content that is written.
- Writes are serialized with one process lock. A bot or FileBrowser writing the same file at the same moment is not locked against. That is an inherent risk of a shared Drive.

## Interaction with auto-ingest

The write tools do not call ingest directly. The watcher (and the 60-second scan as a fallback) picks up their changes through the same path as changes from FileBrowser: a new or changed file is ingested after the debounce, and a deleted file triggers delete sync. Move or rename = delete the old document + ingest the new one. Moving a file out of an ingested folder (for example to `dokumen/`) removes its document from Hindsight. Deletion is still debounced, and the safeguard "the scan is skipped when `/drive` is empty" is unchanged. See [Auto-ingest rules](auto-ingest.md).

Back to the [documentation index](../README.md).
