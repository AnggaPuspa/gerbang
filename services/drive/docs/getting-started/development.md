# Development: run locally and test

## Run locally

Without Docker (Python 3.12+):

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt     # Windows: .venv\Scripts\pip
export DRIVE_MCP_TOKEN="$(openssl rand -hex 24)"
export DRIVE_ROOT=./sample-drive STATE_DB=./state/bridge.db
.venv/bin/uvicorn --factory app.main:create_app --port 8000
```

With Docker:

```bash
docker compose -f docker-compose.local.yml up --build
# Another Drive: LOCAL_DRIVE_PATH=/path/to/folder docker compose -f docker-compose.local.yml up --build
```

Quick test:

```bash
curl -s http://localhost:8000/health
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost:8000/mcp     # 401
curl -s -X POST http://localhost:8000/mcp \
  -H "Authorization: Bearer $DRIVE_MCP_TOKEN" \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_files","arguments":{}}}'
```

## Tests

```bash
.venv/bin/pytest
```

Test coverage: the write tools (`tests/test_writer.py`, `tests/test_write_tools.py`: traversal, absolute paths, symlinks outside the root per tool and TOCTOU, protected areas and their parents, overwrite/move without permission, append, size limits, name sanitizing, deleting a non-empty folder, write mode off, annotations, auth, and end-to-end ingest with a mock Hindsight), Bearer auth (empty header, wrong token, wrong scheme), the Host allowlist, path traversal and symlinks outside the root, dotfiles and `lost+found`, text/PDF/DOCX extraction, bank mapping (including `personal` and `seed`), SHA-256 dedupe, debounce and the stability check, delete sync, retry after 429 and 5xx, and one end-to-end test (lifespan + a real watchdog + a mock Hindsight API). The symlink tests are skipped on Windows without the right to create symlinks.

The code layout is in [Code structure](../reference/structure.md).

Back to the [documentation index](../README.md).
