# Code structure

Layout of the `app/` package and the other top-level folders.

```
app/
  config.py      Settings from environment variables
  paths.py       Safe Drive access: path normalization, traversal blocking, hides dotfiles and lost+found
  extract.py     Text extraction: UTF-8, PDF (pypdf), DOCX (python-docx), SHA-256 hash
  mapping.py     Folder -> Hindsight bank mapping
  state.py       SQLite state (/state/bridge.db), also the ingest queue
  auth.py        Bearer token middleware (hmac.compare_digest)
  mcp_server.py  MCPServer + 11 read tools (6 Drive, 4 LMS, 1 preview) + 5 write tools when write mode is on
  writer.py      Safe write operations: dir_fd/O_NOFOLLOW, atomic write, protected areas, size limits
  lms.py         LMS snapshot reader (courses/_lms/snapshot.json), pure filter logic
  lms_live/      Live Moodle tools: read-only REST client, guarded download, fences, matching, tool modules (tools*.py)
  hindsight.py   Hindsight API client with 429/5xx backoff
  ingest.py      Serial queue, debounce, stability check, dedupe, delete sync, periodic scan
  watcher.py     watchdog integration
  main.py        ASGI app (/health + /mcp), lifespan
tests/           pytest, including a mock Hindsight API
sample-drive/    Sample Drive content for local tests
```

Related: [MCP tools](mcp-tools.md), [Write tools](write-tools.md), [Binary upload](binary-upload.md), [File preview](file-preview.md), [Auto-ingest rules](auto-ingest.md).

Back to the [documentation index](../README.md).
