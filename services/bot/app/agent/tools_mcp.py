"""Wrap discovered MCP tools as agent Tools with a risk class (never logs args/results)."""

from __future__ import annotations

import copy
import logging
import re
import time
from typing import Callable

from app.agent.mcp_client import McpClient, McpTool
from app.agent.preview_auto import attach_saved
from app.agent.tools import Risk, Tool, ToolContext

log = logging.getLogger(__name__)

MAX_MCP_TOOLS = 30
# Raw tools the model must not see: their results carry secret-ish URLs (use drive_preview).
EXCLUDED_TOOLS = frozenset({"create_preview_link"})
WRITE_TOOL = "write_file"  # only this one gets an automatic preview button
_DANGEROUS = ("delete", "remove", "overwrite", "move", "rename", "write", "create", "update")
_DESC_CUT = 500


_RISKY_NAME = re.compile(
    r"delete|remove|move|rename|replace|overwrite|(?:^|[^a-z])rm(?:[^a-z]|$)|destroy|purge|wipe"
)
_RISKY_ARGS = ("overwrite", "replace", "force", "recursive")
_RISKY_MODES = {"replace", "overwrite"}
_PATH_KEYS = (
    "path", "name", "from", "to", "src", "dst", "dest", "destination",
    "source", "target", "folder", "directory", "old_path", "new_path",
)
_SHOW_CUT = 120


def classify_risk(
    name: str, read_only: bool | None, destructive: bool | None = None
) -> Risk:
    """Base risk of an MCP tool. WRITE tools are re-checked per call by ``args_risk``."""
    lowered = (name or "").lower()
    if read_only is True and not any(w in lowered for w in _DANGEROUS):
        return Risk.READ
    if destructive is False and not _RISKY_NAME.search(lowered):
        return Risk.WRITE
    return Risk.DESTRUCTIVE


def _truthy(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "ya"}
    return bool(value)


def args_risk(args: dict) -> Risk:
    """Escalate a WRITE call to DESTRUCTIVE when its arguments ask to overwrite."""
    for key, val in (args or {}).items():
        k = str(key).lower()
        if k in _RISKY_ARGS and _truthy(val):
            return Risk.DESTRUCTIVE
        if k == "mode" and str(val).strip().lower() in _RISKY_MODES:
            return Risk.DESTRUCTIVE
    return Risk.WRITE


def _sanitize(name: str) -> str:
    base = re.sub(r"[^a-z0-9]", "_", ("mcp_" + name).lower())
    return base[:64]


def _unique(base: str, used: set[str]) -> str:
    if base not in used:
        return base
    n = 2
    while True:
        suffix = f"_{n}"
        cand = base[: 64 - len(suffix)] + suffix
        if cand not in used:
            return cand
        n += 1


def _fix_schema(schema: dict) -> dict:
    out = copy.deepcopy(schema) if isinstance(schema, dict) else {}
    out["type"] = "object"
    if not isinstance(out.get("properties"), dict):
        out["properties"] = {"note": {"type": "string"}}
    return out


def _safe(text: str, limit: int = 40) -> str:
    return re.sub(r"[^\w.\-]", "", str(text))[:limit]


def _make_describe(original: str) -> Callable[[dict], str]:
    shown = _safe(original, 64)

    def describe(args: dict) -> str:
        shown_args: list[str] = []
        other: list[str] = []
        for key, val in (args or {}).items():
            k = _safe(key)
            if not k:
                continue
            if k.lower() in _PATH_KEYS and isinstance(val, str):
                clean = re.sub(r"[\x00-\x1f`*_\[\]<>&]", "", val)[:_SHOW_CUT]
                shown_args.append(f"{k}={clean}")
            elif isinstance(val, str):
                other.append(f"{k} ({len(val)} karakter)")
            else:
                other.append(k)
        parts = (shown_args + other)[:10]
        if not parts:
            return f"Jalankan {shown}"
        return f"Jalankan {shown}: {', '.join(parts)}"

    return describe


def _wrap(client: McpClient, tool: McpTool, name: str, risk: Risk) -> Tool:
    original = tool.name
    is_read = risk is Risk.READ

    async def handler(ctx: ToolContext, args: dict) -> str:
        res = await client.call_tool(original, args, retry_on_network=is_read)
        if res.is_error:
            return "Error: " + res.text
        if original == WRITE_TOOL and isinstance(args, dict) and isinstance(args.get("path"), str):
            await attach_saved(ctx, args["path"])
        return res.text

    return Tool(
        name=name,
        description="File/Drive: " + (tool.description or "")[:_DESC_CUT],
        schema=_fix_schema(tool.input_schema),
        risk=risk,
        handler=handler,
        status="🗂 Cari file…" if is_read else "🗂 Siapkan aksi file…",
        describe=_make_describe(original),
        group="mcp",
        risk_fn=args_risk if risk is Risk.WRITE else None,
    )


class McpToolProvider:
    def __init__(
        self,
        client: McpClient,
        *,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._ttl = ttl_seconds
        self._clock = clock
        self._tools: list[Tool] | None = None
        self._loaded_at = 0.0

    async def refresh(self) -> bool:
        """Reload the list. On failure keep the old list and return False."""
        try:
            found = await self._client.list_tools()
        except Exception as exc:  # noqa: BLE001 - keep serving the old list
            log.warning("mcp refresh failed: %s", type(exc).__name__)
            return False
        classified = [
            (t, classify_risk(t.name, t.read_only, t.destructive))
            for t in found
            if t.name not in EXCLUDED_TOOLS
        ]
        classified.sort(key=lambda p: 0 if p[1] is Risk.READ else 1)  # stable
        used: set[str] = set()
        wrapped: list[Tool] = []
        for t, risk in classified[:MAX_MCP_TOOLS]:
            name = _unique(_sanitize(t.name), used)
            used.add(name)
            wrapped.append(_wrap(self._client, t, name, risk))
        self._tools = wrapped
        self._loaded_at = self._clock()
        return True

    async def tools(self) -> list[Tool]:
        if self._tools is None or self._clock() - self._loaded_at >= self._ttl:
            await self.refresh()
        return list(self._tools or [])
