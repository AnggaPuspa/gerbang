# Development

Set up a local environment, run the tests, and find your way around the code.

## Set up and test

1. Create a virtual environment and install the development requirements.

   ```bash
   python -m venv .venv
   .venv/bin/pip install -r requirements-dev.txt
   ```

2. Run the test suite. It runs offline with mocks. The baseline is 315 passing tests.

   ```bash
   .venv/bin/python -m pytest -q
   ```

To run the gateway locally, follow the [Quick start](../../README.md#quick-start-local).

## Layout

- `gateway/`: app, config, auth, proxy, policy, rewrite, sse, jsonrpc, admin, hashpw, and the optional drive upstream (drive_upstream, drive_route, lms_policy, ratelimit, breaker, audit).
- `gateway/oauth/`: metadata, register, cimd, jwks, client_auth, authorize, token, revoke, pkce, store.
- `gateway/static/`: page assets (CSS, fonts, images).
- `tests/`: the test suite.
- `tools/`: visual smoke script (`tools/smoke_pages.py`) and the end-to-end script `tools/e2e_local.py`. The script runs the real gerbang-drive app behind the gateway, so it needs the Drive repo's interpreter (it has the mcp SDK): `cd ../gerbang-drive && .venv/bin/python ../gerbang-gateway/tools/e2e_local.py`. `tests/test_e2e_drive.py` runs it for you and skips when `../gerbang-drive` (or `DRIVE_MCP_SERVER_PATH`) or its `.venv` (or `DRIVE_MCP_PYTHON`) is missing.
- `docs/`: documentation.
- `scripts/smoke.sh`: smoke test for a running gateway.
