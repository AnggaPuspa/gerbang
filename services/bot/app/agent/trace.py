"""Deterministic session action trace: what tools did in a turn, as compact facts.

Lines are built only from tool names, call arguments and tool result text (never
model text). They hold references a later turn can reuse (paths, plan ids, task
names), no raw tool output and no URLs, and are capped. Nothing here is logged.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from app.agent.guards import ToolRecord, is_failure
from app.agent.preview import redact_preview_urls
from app.agent.scrub import is_secret

MARKER = "Jejak aksi:"
MAX_LINES = 8
MAX_LINE = 160
MAX_REFS = 3
MAX_REF = 90

OK, FAILED, PENDING, CANCELLED, CUT = "berhasil", "gagal", "menunggu_konfirmasi", "dibatalkan", "diputus"

_URL = re.compile(r"\w+://\S+|\bwww\.\S+", re.IGNORECASE)
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")
_SAVED_PATH = re.compile(r"(?:Tersimpan di Drive|Sudah tersimpan sebelumnya di Drive|Catatan tersimpan):\s*([^\n|]+)")
_STEP = re.compile(r"\(langkah=([a-z_]{3,30})\)")
_PLAN = re.compile(r"plan_id=([A-Za-z0-9_-]{8,40})")
_PATH_KEYS = ("path", "drive_path", "folder", "directory")
_FROM_KEYS = ("from", "src", "source", "old_path")
_TO_KEYS = ("to", "dst", "dest", "destination", "new_path")
_SEARCHY = ("search", "find", "list", "tree")


def _clean(value: Any, limit: int = MAX_REF) -> str:
    text = _URL.sub("", redact_preview_urls(str(value or "")))
    text = _CTRL.sub(" ", text).strip()
    if is_secret(text):
        return ""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def _args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw) if raw and str(raw).strip() else {}
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _first(args: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return _clean(value)
    return ""


def _arg_ref(args: dict) -> str:
    """Target from call arguments: path, from->to, plan id, task or bank."""
    src, dst = _first(args, _FROM_KEYS), _first(args, _TO_KEYS)
    path = f"{src}->{dst}" if src and dst else _first(args, _PATH_KEYS) or dst or src
    parts = [
        f"{label}={val}"
        for label, val in (
            ("path", path),
            ("plan", _first(args, ("plan_id",))),
            ("tugas", _first(args, ("task",))),
            ("bank", _first(args, ("bank",))),
        )
        if val
    ]
    return " ".join(parts[:3])


def _result_paths(text: str) -> list[str]:
    paths: list[str] = []
    for m in _SAVED_PATH.finditer(text):
        p = _clean(m.group(1))
        if p and p not in paths:
            paths.append(p)
    return paths[:MAX_REFS]


def _listed_paths(text: str) -> list[str]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    found: list[str] = []

    def walk(node: Any) -> None:
        if len(found) >= MAX_REFS:
            return
        if isinstance(node, dict):
            p = node.get("path")
            if isinstance(p, str) and p.strip():
                found.append(_clean(p))
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return found[:MAX_REFS]


def _reference(rec: ToolRecord) -> str:
    args = _args(rec.args)
    text = rec.text or ""
    ref = ""
    if rec.kind == "result":
        paths = _result_paths(text)
        if paths:
            ref = "path=" + ", ".join(paths)
        elif any(w in rec.name for w in _SEARCHY):
            listed = _listed_paths(text)
            ref = "hasil=" + ", ".join(listed) if listed else ""
        plan = _PLAN.search(text)
        if plan and rec.name == "lms_tugas_cek":
            ref = f"plan={plan.group(1)}"
        step = _STEP.search(text)
        if step and rec.name == "lms_tugas_kumpul":
            ref = f"langkah={step.group(1)}"
    task = _first(args, ("task",))
    hint = f"tugas={task}" if task and ref and "tugas=" not in ref else ""
    return " ".join(x for x in (ref or _arg_ref(args), hint) if x)


def _status(rec: ToolRecord) -> str:
    if rec.kind == "confirm":
        return PENDING
    if rec.name == "lms_tugas_kumpul" and rec.kind == "result" and not (rec.text or "").startswith("Berhasil"):
        return FAILED  # every non-success outcome of a submit (refused, failed step, unconfirmed)
    return FAILED if is_failure(rec.kind, rec.text) else OK


def _line(name: str, status: str, ref: str) -> str:
    line = f"- {_clean(name, 40)} {status}" + (f" {ref}" if ref else "")
    return line if len(line) <= MAX_LINE else line[: MAX_LINE - 1].rstrip() + "\u2026"


def build_lines(
    records: Iterable[ToolRecord],
    pending: tuple[str, dict] | None = None,
    *,
    cut: bool = False,
) -> tuple[str, ...]:
    """Trace lines in call order (deduplicated, newest ``MAX_LINES`` kept).

    ``cut`` marks a turn that an error ended before the model could answer.
    """
    out: list[str] = []
    for rec in records:
        line = _line(rec.name, _status(rec), _reference(rec))
        if line not in out:
            out.append(line)
    if pending is not None:
        tool, args = pending
        line = _line(tool, PENDING, _arg_ref(_args(args)))
        if line not in out:
            out.append(line)
    if cut and out:
        out.append(f"- giliran {CUT} karena error")
    return tuple(out[-MAX_LINES:])


def format_block(lines: Iterable[str]) -> str:
    lines = tuple(lines)
    return f"{MARKER}\n" + "\n".join(lines) if lines else ""


def action_line(tool: str, status: str, args: dict | None = None, detail: str = "") -> tuple[str, ...]:
    """A single decision line, e.g. for a cancelled or confirmed action."""
    ref = _arg_ref(_args(args or {})) or _clean(detail, 80)
    return (_line(tool, status, ref),)
