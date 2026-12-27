"""JSON-RPC 2.0 helpers: parsing single or batch bodies and building errors."""
from __future__ import annotations

import json
from typing import Any

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class ParseFailure(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def parse_body(body: bytes) -> tuple[list[Any], bool]:
    """Return (messages, is_batch). Raises ParseFailure on malformed input."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ParseFailure(PARSE_ERROR, "Parse error") from None
    if isinstance(data, list):
        if not data:
            raise ParseFailure(INVALID_REQUEST, "Empty batch")
        return data, True
    return [data], False


def error_response(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def is_request(msg: Any) -> bool:
    return isinstance(msg, dict) and isinstance(msg.get("method"), str) and "id" in msg


def id_key(msg_id: Any) -> str:
    """Hashable key that keeps 1 and "1" distinct."""
    return json.dumps(msg_id, sort_keys=True)
