"""Manual pre-deploy check of the MCP server (gerbang-drive).

    MCP_SERVER_URL=https://host/mcp MCP_AUTH_TOKEN=... python -m scripts.mcp_probe

Connects over Streamable HTTP and prints the negotiated protocol version,
whether a session id was assigned (never the id), each tool with its
read-only hint and the risk the bot computes, and the tool count. The token
and the URL are never printed. Exit codes: 0 ok, 1 connection or auth
failure, 2 usage or configuration error.
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Callable
from urllib.parse import urlsplit

import httpx

from app.agent.mcp_client import McpClient
from app.agent.tools_mcp import classify_risk

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


def _valid_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _hint(read_only: bool | None) -> str:
    return "unset" if read_only is None else str(read_only).lower()


def _risk_name(risk: object) -> str:
    return str(getattr(risk, "value", risk))


async def probe(
    url: str,
    token: str,
    http: httpx.AsyncClient | None = None,
    out: Callable[[str], object] = print,
) -> int:
    if not url or not _valid_url(url):
        out("MCP_SERVER_URL kosong atau bukan URL http(s).")
        return EXIT_USAGE
    own = http is None
    client_http = http if http is not None else httpx.AsyncClient()
    client = McpClient(url, token or "", http=client_http)
    try:
        try:
            tools = await client.list_tools()
        except Exception as exc:  # noqa: BLE001 - report the type only
            out(f"Gagal terhubung: {type(exc).__name__}")
            return EXIT_FAILED
        out(f"Protocol version: {client.protocol_version or 'unknown'}")
        out(f"Session id assigned: {'yes' if client.session_id else 'no'}")
        for t in tools:
            risk = _risk_name(classify_risk(t.name, t.read_only))
            out(f"  {t.name} read_only={_hint(t.read_only)} risk={risk}")
        out(f"Tools: {len(tools)}")
        return EXIT_OK
    finally:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 - best effort
            pass
        if own:
            await client_http.aclose()


def main() -> int:
    url = os.environ.get("MCP_SERVER_URL", "").strip()
    token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if not url:
        print("MCP_SERVER_URL belum diisi.", file=sys.stderr)
        return EXIT_USAGE
    return asyncio.run(probe(url, token))


if __name__ == "__main__":
    raise SystemExit(main())
