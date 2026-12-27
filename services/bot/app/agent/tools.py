"""Tool registry for the personal agent: validation, risk gate, timeouts, output cut."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Awaitable, Callable, Literal

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
CUT_SUFFIX = "… [dipotong]"


class Risk(Enum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


@dataclass
class ToolContext:
    bot_data: dict
    bot: Any
    chat_id: int
    now: datetime
    mode: Literal["chat", "routine"] = "chat"
    attachment: dict | None = None  # {"file_id", "name", "size"} of a document in this message
    user_text: str = ""  # text of the user message being answered; used only by drive_upload
    recent: Any = None  # RecentItem of this message's photo/document; used only by drive_upload
    # PreviewButton items added by drive_preview / lms_materi_ambil; shown on the final answer.
    preview_buttons: list = field(default_factory=list)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    risk: Risk
    handler: Callable[[ToolContext, dict], Awaitable[str]]
    status: str
    describe: Callable[[dict], str] | None = None
    group: str = ""
    risk_fn: Callable[[dict], "Risk"] | None = None
    timeout: float | None = None  # slow tools (file transfer) may exceed the default
    # Builds the confirmation text from trusted stored state; None cancels the call.
    confirm_summary: Callable[["ToolContext", dict], str | None] | None = None

    def effective_risk(self, args: dict) -> "Risk":
        """Per-call risk. A risk_fn may only raise the base risk, never lower it."""
        if self.risk_fn is None:
            return self.risk
        try:
            dyn = self.risk_fn(args)
        except Exception:  # noqa: BLE001 - fail closed
            return Risk.DESTRUCTIVE
        order = (Risk.READ, Risk.WRITE, Risk.DESTRUCTIVE)
        return dyn if order.index(dyn) > order.index(self.risk) else self.risk


@dataclass(frozen=True)
class PendingSpec:
    tool: str
    args: dict
    summary: str


@dataclass(frozen=True)
class ToolOutcome:
    kind: Literal["result", "error", "confirm"]
    text: str
    pending: PendingSpec | None = None


# ---------------------------------------------------------------- validator

def _type_ok(kind: str, value: Any) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "null":
        return value is None
    return True


def _check(schema: dict, value: Any, path: str) -> tuple[Any, str | None]:
    kind = schema.get("type")
    if isinstance(kind, str) and not _type_ok(kind, value):
        return None, f"{path} harus bertipe {kind}"
    if "enum" in schema and value not in schema["enum"]:
        opts = ", ".join(str(o) for o in schema["enum"])
        return None, f"{path} harus salah satu dari: {opts}"
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            return None, f"{path} minimal {schema['minLength']} karakter"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return None, f"{path} maksimal {schema['maxLength']} karakter"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return None, f"{path} minimal {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return None, f"{path} maksimal {schema['maximum']}"
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        out = []
        for i, item in enumerate(value):
            cleaned, err = _check(schema["items"], item, f"{path}[{i}]")
            if err:
                return None, err
            out.append(cleaned)
        return out, None
    if isinstance(value, dict):
        return _check_object(schema, value, path, drop_unknown=False)
    return value, None


def _check_object(
    schema: dict, value: dict, path: str, *, drop_unknown: bool
) -> tuple[dict | None, str | None]:
    props = schema.get("properties") or {}
    for req in schema.get("required") or []:
        if req not in value:
            name = f"{path}.{req}" if path else req
            return None, f"{name} wajib diisi"
    out: dict = {}
    for key, val in value.items():
        sub = props.get(key)
        if sub is None:
            if not drop_unknown:
                out[key] = val
            continue
        name = f"{path}.{key}" if path else key
        cleaned, err = _check(sub, val, name)
        if err:
            return None, err
        out[key] = cleaned
    return out, None


def validate_args(schema: dict, args: Any) -> tuple[dict | None, str | None]:
    """Return (cleaned_args, None) or (None, error text). Unknown top-level keys are dropped."""
    if not isinstance(args, dict):
        return None, "Argumen tidak valid: harus berupa objek JSON"
    cleaned, err = _check_object(schema, args, "", drop_unknown=True)
    if err:
        return None, f"Argumen tidak valid: {err}"
    return cleaned, None


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit, 0)] + CUT_SUFFIX


# ----------------------------------------------------------------- registry

class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.hints = True  # False restores the terse pre-Phase-7 error texts (evals only)

    def register(self, tool: Tool) -> None:
        if not isinstance(tool.name, str) or not NAME_RE.match(tool.name):
            raise ValueError("nama tool tidak valid")
        if not isinstance(tool.schema, dict) or tool.schema.get("type") != "object":
            raise ValueError(f"schema tool {tool.name} harus bertipe object")
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name} sudah terdaftar")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    @property
    def tools(self) -> list[Tool]:
        return list(self._tools.values())

    def names(self) -> list[str]:
        return list(self._tools)

    def unknown_tool_text(self, name: object) -> str:
        """Error for a tool name that does not exist, with the closest real names."""
        from app.agent.hints import closest, safe_text

        if not self.hints:
            return "Tool tidak dikenal"
        shown = safe_text(name, 64)
        near = closest(shown, self._tools)
        if near:
            return f"Tool '{shown}' tidak dikenal. Mungkin maksudmu: {', '.join(near)}."
        some = ", ".join(list(self._tools)[:10])
        return f"Tool '{shown}' tidak dikenal. Tool yang ada antara lain: {some}."

    def openai_tools(
        self,
        allow_destructive: bool,
        groups: "frozenset[str] | None" = None,
        core: "frozenset[str]" = frozenset(),
    ) -> list[dict]:
        """Tool specs for the model, sorted by name so the serialized list is byte-stable.

        ``groups`` limits them to those groups plus ``core``.
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.schema,
                },
            }
            for t in sorted(self._tools.values(), key=lambda x: x.name)
            if (allow_destructive or t.risk is not Risk.DESTRUCTIVE)
            and (groups is None or t.group in groups or t.name in core)
        ]

    async def execute(
        self,
        ctx: ToolContext,
        name: str,
        raw_args: str,
        *,
        deadline: float,
        tool_timeout: float,
        output_chars: int,
    ) -> ToolOutcome:
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return ToolOutcome("error", self.unknown_tool_text(name))
        if raw_args is None or not str(raw_args).strip():
            parsed: Any = {}
        else:
            try:
                parsed = json.loads(raw_args)
            except (ValueError, TypeError):
                return ToolOutcome(
                    "error", _with_schema("Argumen tidak valid: bukan JSON yang benar", tool, self.hints)
                )
        if not isinstance(parsed, dict):
            return ToolOutcome(
                "error", _with_schema("Argumen tidak valid: harus berupa objek JSON", tool, self.hints)
            )
        args, err = validate_args(tool.schema, parsed)
        if err or args is None:
            return ToolOutcome("error", _with_schema(err or "Argumen tidak valid", tool, self.hints))
        if tool.effective_risk(args) is Risk.DESTRUCTIVE:
            if ctx.mode == "routine":
                return ToolOutcome("error", "Aksi ini butuh konfirmasi dan tidak bisa dijalankan dari rutinitas")
            summary = _default_summary(tool, args)
            if tool.confirm_summary is not None:
                try:
                    built = tool.confirm_summary(ctx, args)
                except Exception as exc:  # noqa: BLE001 - fail closed
                    log.warning("confirm_summary %s failed: %s", tool.name, type(exc).__name__)
                    built = None
                if not built:
                    return ToolOutcome(
                        "error",
                        "Aksi tidak bisa dikonfirmasi: data persiapan tidak ditemukan atau "
                        "kedaluwarsa. Jalankan pengecekan lagi.",
                    )
                summary = built
            return ToolOutcome(
                "confirm",
                "Butuh konfirmasi pengguna sebelum dijalankan",
                PendingSpec(tool.name, args, summary),
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ToolOutcome("error", "Error: waktu habis")
        if tool.timeout is not None:
            limit = max(tool.timeout, tool_timeout)
        else:
            limit = min(tool_timeout, remaining)
        return await self._run(tool, ctx, args, limit, output_chars)

    async def run_confirmed(
        self,
        ctx: ToolContext,
        name: str,
        args: dict,
        *,
        tool_timeout: float,
        output_chars: int,
    ) -> ToolOutcome:
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return ToolOutcome("error", self.unknown_tool_text(name))
        cleaned, err = validate_args(tool.schema, args)
        if err or cleaned is None:
            return ToolOutcome("error", err or "Argumen tidak valid")
        limit = max(tool.timeout, tool_timeout) if tool.timeout is not None else tool_timeout
        return await self._run(tool, ctx, cleaned, limit, output_chars)

    async def _run(
        self, tool: Tool, ctx: ToolContext, args: dict, timeout: float, output_chars: int
    ) -> ToolOutcome:
        try:
            result = await asyncio.wait_for(tool.handler(ctx, args), timeout=timeout)
        except asyncio.TimeoutError:
            log.warning("tool %s timeout", tool.name)
            return ToolOutcome("error", "Error: waktu habis" + (". " + HINT_TIMEOUT if self.hints else ""))
        except Exception as exc:  # noqa: BLE001 - mapped to an error outcome
            log.warning("tool %s failed: %s", tool.name, type(exc).__name__)
            return ToolOutcome("error", "Error: tool gagal dijalankan" + (". " + HINT_FAILED if self.hints else ""))
        text = result if isinstance(result, str) else str(result)
        return ToolOutcome("result", _cut(text, output_chars))


HINT_TIMEOUT = "Coba lagi dengan permintaan yang lebih sempit, atau pakai sumber lain."
HINT_FAILED = (
    "Coba argumen lain atau tool lain; kalau tetap gagal, sampaikan ke pengguna apa adanya."
)


def _with_schema(message: str, tool: "Tool", enabled: bool = True) -> str:
    from app.agent.hints import schema_hint

    hint = schema_hint(tool.schema) if enabled else ""
    return f"{message}. {hint}" if hint else message


def _default_summary(tool: Tool, args: dict) -> str:
    if tool.describe is not None:
        try:
            return str(tool.describe(args))
        except Exception as exc:  # noqa: BLE001
            log.warning("describe %s failed: %s", tool.name, type(exc).__name__)
    return f"Jalankan {tool.name}"
