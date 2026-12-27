"""Friendly Indonesian text for the result of a confirmed tool run (never raw JSON).

Pure and deterministic. ``format_confirmed_result`` turns the raw tool text (the Drive
MCP server answers with JSON such as ``{"status":"deleted","path":"a.jpg","type":"file",
"size":80841}``) into one short sentence. Human sentences from other tools pass through
unchanged apart from cleaning. Errors become a short friendly reason, no stack traces.
"""
from __future__ import annotations

import html
import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any

from app.i18n import t

MAX_PATH_SHOW = 120
MAX_TEXT = 2000
MAX_FIELDS = 8
MAX_VALUE = 120
MAX_REASON = 160

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_CODE = re.compile(r"`([^`\n]+)`")
_SRC_KEYS = ("from", "source", "src", "old_path", "from_path")
_DST_KEYS = ("path", "to", "destination", "dst", "dest", "new_path", "to_path")
_FOLDER_TYPES = {"directory", "folder", "dir"}
_FAILED = {"failed", "error", "fail", "denied", "rejected"}

# (needle in lowercase server text, catalog key of the reason); first match wins.
_REASONS = (
    ("protected", "agent.REASON_PROTECTED"),
    ("not empty", "agent.REASON_NOT_EMPTY"),
    ("not found", "agent.REASON_NOT_FOUND"),
    ("already exists", "agent.REASON_EXISTS"),
    ("exists", "agent.REASON_EXISTS"),
    ("read-only", "agent.REASON_READ_ONLY"),
    ("write mode", "agent.REASON_WRITE_OFF"),
    ("writes are disabled", "agent.REASON_WRITE_OFF"),
    ("too large", "agent.REASON_TOO_LARGE"),
    ("over the", "agent.REASON_OVER_LIMIT"),
    ("not allowed for writing", "agent.REASON_NOT_ALLOWED"),
    ("permission denied", "agent.REASON_PERMISSION"),
    ("timeout", "agent.REASON_TIMEOUT"),
    ("waktu habis", "agent.REASON_TIMEOUT"),
)
_FAIL_PREFIXES = ("Gagal", "Ditolak", "LMS menolak", "Failed", "Rejected", "LMS rejected")
_ACTIONS = ("delete", "move", "write", "append", "create_folder")


@dataclass(frozen=True)
class ConfirmedResult:
    text: str  # Telegram HTML, safe to send with parse_mode=HTML
    ok: bool
    kind: str  # delete|move|write|append|create_folder|generic|text|error
    path: str | None = None  # final path (destination for a move)
    plain: str = ""  # same sentence without markup, for the chat context
    extra: dict = field(default_factory=dict)


def human_size(n: Any) -> str | None:
    """80841 -> '79 KB', 1572864 -> '1,5 MB'. None when not a usable size."""
    if isinstance(n, bool) or not isinstance(n, (int, float)) or n < 0:
        return None
    if n < 1024:
        return f"{int(n)} B"
    if n < 1024 * 1024:
        return f"{round(n / 1024)} KB"
    mb = f"{n / (1024 * 1024):.1f}".rstrip("0").rstrip(".")
    return f"{mb.replace('.', ',')} MB"


def _clean(text: Any, limit: int) -> str:
    out = _CTRL.sub("", str(text)).replace("\r", "").strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "\u2026"


def _show_path(path: str) -> str:
    """Path for display inside backticks: no backticks/newlines, long ones keep the tail."""
    p = re.sub(r"\s+", " ", _CTRL.sub("", path)).replace("`", "'").strip()
    return p if len(p) <= MAX_PATH_SHOW else "\u2026" + p[-(MAX_PATH_SHOW - 1):]


def _q(path: str) -> str:
    return f"`{_show_path(path)}`"


def _to_html(plain: str, markup: bool) -> str:
    esc = html.escape(plain, quote=False)
    return _CODE.sub(r"<code>\1</code>", esc) if markup else esc


def _result(plain: str, ok: bool, kind: str, path: str | None = None, **extra: Any) -> ConfirmedResult:
    markup = kind != "text"
    return ConfirmedResult(_to_html(plain, markup), ok, kind, path, plain, extra)


# ----------------------------------------------------------------- parsing
def _loads(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _parse(raw: str) -> Any:
    """JSON value from the text, also when embedded after/before prose. None if none."""
    data = _loads(raw)
    if data is not None:
        return data
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        data = _loads(raw[start : end + 1])
        if isinstance(data, dict):
            return data
    return None


def _salvage(raw: str) -> dict:
    """Scalar "key": value pairs from broken JSON, so partial output still reads well."""
    found: dict = {}
    for m in re.finditer(r'"(\w{1,40})"\s*:\s*(?:"((?:[^"\\]|\\.)*)"|(-?\d+(?:\.\d+)?)|(true|false))', raw):
        key = m.group(1)
        if m.group(2) is not None:
            found[key] = m.group(2)
        elif m.group(3) is not None:
            found[key] = float(m.group(3)) if "." in m.group(3) else int(m.group(3))
        else:
            found[key] = m.group(4) == "true"
    return found


def _first(data: dict, keys: tuple[str, ...], args: dict) -> str | None:
    for source in (data, args):
        for key in keys:
            val = source.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _short_tool(tool_name: str) -> str:
    name = (tool_name or "").lower()
    return name[4:] if name.startswith("mcp_") else name


# ------------------------------------------------------------------ errors
def _reason(text: str) -> str:
    low = text.lower()
    for needle, key in _REASONS:
        if needle in low:
            return t(key)
    short = _clean(re.sub(r"[{}\[\]]", "", text), MAX_REASON)
    return short or t("agent.REASON_UNKNOWN")


def _action(kind: str) -> str:
    return t(f"agent.ACTION_{kind.upper()}")


def _action_kind(tool: str, args: dict) -> str | None:
    for key in _ACTIONS:
        if key in tool:
            return key
    if "rename" in tool:
        return "move"
    return None


def _error(tool_name: str, args: dict, text: str) -> ConfirmedResult:
    tool = _short_tool(tool_name)
    kind = _action_kind(tool, args)
    reason = _reason(re.sub(r"^\s*(error|gagal)\s*:?\s*", "", text, flags=re.I))
    path = _first({}, _SRC_KEYS + _DST_KEYS, args) if kind else None
    if kind and path:
        plain = t("agent.FAILED_PATH", action=_action(kind), path=_q(path), reason=reason)
    elif kind:
        plain = t("agent.FAILED_ACTION", action=_action(kind), reason=reason)
    else:
        plain = t("agent.FAILED_GENERIC", reason=reason)
    return _result(plain, False, "error", None)


def _is_error(data: Any, raw: str) -> str | None:
    """The error text when the result is a failure, else None."""
    if isinstance(data, dict):
        err = data.get("error")
        if err not in (None, "", False):
            return str(err if not isinstance(err, dict) else err.get("message", ""))
        status = str(data.get("status", "")).lower()
        if data.get("isError") is True or data.get("ok") is False or status in _FAILED:
            return str(data.get("message") or data.get("detail") or data.get("status") or "")
        return None
    if re.match(r"\s*error\b", raw, flags=re.I):
        return raw
    return None


# ----------------------------------------------------------------- success
def _delete(data: dict, args: dict) -> ConfirmedResult:
    path = _first(data, ("path",), args) or ""
    kind = str(data.get("type", "")).lower()
    if kind in _FOLDER_TYPES:
        plain = t("agent.DONE_FOLDER_DELETED", path=_q(path))
    elif kind == "file":
        size = human_size(data.get("size"))
        tail = f" ({size})" if size else ""
        plain = t("agent.DONE_FILE_DELETED", path=_q(path), tail=tail)
    else:
        plain = t("agent.DONE_PATH_DELETED", path=_q(path))
    return _result(plain, True, "delete", path or None, type=kind or None, size=data.get("size"))


def _move(data: dict, args: dict) -> ConfirmedResult:
    src = _first(data, _SRC_KEYS, args)
    dst = _first(data, _DST_KEYS, args)
    if not src or not dst:
        plain = t("agent.DONE_PATH_MOVED", path=_q(dst)) if dst else t("agent.CONFIRM_DONE")
        return _result(plain, True, "move", dst)
    kind = str(data.get("type", "")).lower()
    same_dir = posixpath.dirname(src) == posixpath.dirname(dst)
    if same_dir and posixpath.basename(src) != posixpath.basename(dst):
        plain = t("agent.DONE_RENAMED", src=_q(src), name=_q(posixpath.basename(dst)))
    else:
        plain = t("agent.DONE_MOVED", src=_q(src), dst=_q(dst))
    return _result(plain, True, "move", dst, source=src, type=kind or None)


def _write(data: dict, args: dict, status: str, tool: str) -> ConfirmedResult:
    path = _first(data, ("path",), args) or ""
    if str(data.get("type", "")).lower() in _FOLDER_TYPES or "folder" in tool:
        if status == "exists":
            plain = t("agent.FOLDER_EXISTS", path=_q(path))
        else:
            plain = t("agent.DONE_FOLDER_CREATED", path=_q(path))
        return _result(plain, True, "create_folder", path or None)
    if status == "appended":
        return _result(t("agent.DONE_APPENDED", path=_q(path)), True, "append", path or None)
    key = "agent.DONE_FILE_UPDATED" if status == "overwritten" else "agent.DONE_FILE_CREATED"
    kind = "append" if "append" in tool else "write"
    return _result(t(key, path=_q(path)), True, kind, path or None, status=status)


def _generic(data: dict) -> ConfirmedResult:
    msg = data.get("message")
    if isinstance(msg, str) and msg.strip():
        return _result(_clean(msg, MAX_TEXT), True, "text")
    rows = []
    for key, val in data.items():
        if len(rows) >= MAX_FIELDS:
            break
        if isinstance(val, (str, int, float, bool)) and not isinstance(val, dict):
            label = re.sub(r"[^\w .\-]", "", str(key))[:30].replace("_", " ").strip()
            value = _clean(str(val), MAX_VALUE).replace("`", "'").replace("\n", " ")
            if label and value:
                rows.append(f"\u2022 {label}: {value}")
    if not rows:
        return _result(t("agent.CONFIRM_DONE"), True, "generic")
    return _result(t("agent.CONFIRM_DONE") + "\n" + "\n".join(rows), True, "generic")


def _from_dict(tool_name: str, args: dict, data: dict) -> ConfirmedResult:
    status = str(data.get("status", "")).lower()
    tool = _short_tool(tool_name)
    if status == "deleted":
        return _delete(data, args)
    if status == "moved":
        return _move(data, args)
    if status in {"created", "overwritten", "appended", "exists"}:
        return _write(data, args, status, tool)
    return _generic(data)


def format_confirmed_result(tool_name: str, args: dict | None, raw_text: str | None) -> ConfirmedResult:
    """Friendly, localized result for a confirmed tool run. Never returns raw JSON."""
    args = args if isinstance(args, dict) else {}
    raw = _CTRL.sub("", raw_text or "").strip()
    if not raw:
        return _result(t("agent.CONFIRM_DONE"), True, "text")
    data = _parse(raw)
    looks_json = raw[:1] in "{[" or data is not None
    if data is None and looks_json:
        data = _salvage(raw)
    err = _is_error(data, raw)
    if err is not None:
        return _error(tool_name, args, err)
    if isinstance(data, dict):
        return _from_dict(tool_name, args, data)
    if looks_json:
        return _result(t("agent.CONFIRM_DONE"), True, "generic")
    ok = not raw.startswith(_FAIL_PREFIXES)
    return _result(_clean(raw, MAX_TEXT), ok, "text")
