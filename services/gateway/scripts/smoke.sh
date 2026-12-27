#!/usr/bin/env bash
# Smoke test untuk gateway yang sedang berjalan.
# Pakai: PUBLIC_BASE_URL=https://mcp.example.com [STATIC_KEY=...] scripts/smoke.sh
set -euo pipefail

BASE="${PUBLIC_BASE_URL:?isi PUBLIC_BASE_URL}"
BASE="${BASE%/}"

echo "== health"
curl -fsS "$BASE/health"; echo

echo "== 401 challenge (tanpa token)"
curl -sS -i -X POST "$BASE/mcp" \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | sed -n '1,/^\r\?$/p'

echo "== protected resource metadata"
curl -fsS "$BASE/.well-known/oauth-protected-resource"; echo

echo "== authorization server metadata"
curl -fsS "$BASE/.well-known/oauth-authorization-server"; echo

echo "== DCR (klien loopback)"
curl -sS -X POST "$BASE/register" \
  -H 'Content-Type: application/json' \
  -d '{"client_name":"smoke","redirect_uris":["http://127.0.0.1:8765/callback"],"grant_types":["authorization_code","refresh_token"],"response_types":["code"],"token_endpoint_auth_method":"none"}'
echo

if [ -n "${STATIC_KEY:-}" ]; then
  echo "== tools/list dengan key statis"
  curl -sS -X POST "$BASE/mcp" \
    -H "Authorization: Bearer $STATIC_KEY" \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
  echo
else
  echo "(lewati tools/list: STATIC_KEY tidak diisi)"
fi
