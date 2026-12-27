"""Tool and method policy for MCP traffic."""
from __future__ import annotations

from typing import Any

from gateway.auth import Principal
from gateway.config import Settings
from gateway.lms_policy import is_lms_tool
from gateway.jsonrpc import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND

SAFE_METHODS = frozenset({
    "initialize", "ping", "tools/list", "tools/call",
})
SAFE_PREFIXES = ("notifications/", "logging/")


def is_restricted(settings: Settings, principal: Principal) -> bool:
    return principal.kind == "oauth" or settings.static_key_tool_policy == "allowlist"


def tool_allowed(settings: Settings, name: str) -> bool:
    low = name.lower()
    if any(word in low for word in settings.tool_denylist):
        return False
    return low in settings.tool_allowlist


def filter_tools(settings: Settings, tools: list[Any]) -> list[Any]:
    return [t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)
            and tool_allowed(settings, t["name"])]


def _bank_error(settings: Settings, args: Any) -> str | None:
    bank = args.get("bank_id") if isinstance(args, dict) else None
    if not isinstance(bank, str) or not bank.strip():
        return "bank_id is required for this tool; ask the user which bank to save to"
    if not settings.bank_id_regex.fullmatch(bank):
        return "bank_id is not valid"
    if bank.lower() in settings.write_bank_denylist:  # folded: conservative
        return "bank_id is not allowed for writes"
    if settings.write_bank_allowlist and bank not in settings.write_bank_allowlist:  # exact, like upstream
        return "bank_id is not allowed for writes"
    return None


def _update_error(args: Any) -> str | None:
    """Restricted principals may not overwrite an existing document: document_id requires update_mode=append."""
    if not isinstance(args, dict) or args.get("document_id") is None:
        return None
    if args.get("update_mode") != "append":
        return "document_id requires update_mode=append; replacing documents is not allowed"
    return None


def check_message(settings: Settings, msg: Any) -> tuple[int, str] | None:
    """Policy for a restricted principal. Returns (code, message) when the message must be refused."""
    if not isinstance(msg, dict):
        return INVALID_REQUEST, "Invalid Request"
    method = msg.get("method")
    if method is None:
        return None  # a client response to a server request; it cannot invoke anything
    if not isinstance(method, str):
        return INVALID_REQUEST, "Invalid Request"
    if method not in SAFE_METHODS and not method.startswith(SAFE_PREFIXES):
        return METHOD_NOT_FOUND, "Method not found"
    if method != "tools/call":
        return None
    params = msg.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if is_lms_tool(settings, name):
        return None  # served by the drive upstream; arguments are validated there
    if not isinstance(name, str) or not tool_allowed(settings, name):
        return INVALID_PARAMS, "Unknown tool"
    if name.lower() in settings.write_tools:
        problem = _bank_error(settings, params.get("arguments")) or _update_error(params.get("arguments"))
        if problem:
            return INVALID_PARAMS, problem
    return None
