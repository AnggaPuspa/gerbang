"""Native memory tools for the agent: banks, recall, reflect and retain (append only)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from app.agent import copy
from app.agent.tools import Risk, Tool, ToolContext
from app.memory.ask import retrieve_banks
from app.memory.hindsight import (
    RETAIN_MAX_CHARS,
    BankNotAllowed,
    BankNotFound,
    HindsightError,
    HindsightReader,
    HindsightWriter,
    is_valid_bank_id,
)
from app.tz import tz_label

log = logging.getLogger(__name__)

MAX_FACTS = 12
FACT_LINE_CHARS = 300
LADDER_HINT = (
    "Coba kata kunci lebih luas atau susun ulang, bank lain (memory_banks), "
    "memory_overview untuk satu bank, atau cek Drive lewat tool mcp_*."
)
NO_MATCH = "Tidak ada yang cocok. " + LADDER_HINT
OVERVIEW_MAX_LINES = 15
OVERVIEW_MAX_CHARS = 4500
OVERVIEW_STEP_TIMEOUT = 10.0
OVERVIEW_MODELS = 3
OVERVIEW_MODEL_CHARS = 1200
OVERVIEW_DOCS = 8
OVERVIEW_DOC_PULL = 2
OVERVIEW_DOC_CHARS = 700
NO_OVERVIEW = "Tidak ada ringkasan atau fakta untuk bank ini. " + LADDER_HINT
DOMAIN = "Second Brain (memori jangka panjang per bank)."
NOT_FOR = (
    " Bukan untuk file (pakai mcp_*, drive_send, drive_preview) dan bukan untuk "
    "kuliah, tugas, deadline atau materi (pakai lms_*)."
)
ERR_DOWN = "Error: memori tidak bisa dijangkau."  # keep exact: tests and the model rely on it
ERR_BANK_NOT_ALLOWED = "Error: bank tidak tersedia. Pakai memory_banks untuk melihat daftar bank."
ERR_BANK_NOT_FOUND = "Error: bank tidak ditemukan."
ERR_BANK_INVALID = "Error: nama bank tidak valid."

BANK_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"

# Which bank holds what is stated once, in the system prompt (app/agent/prompts.py).


def _bank_prop(desc: str) -> dict:
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "pattern": BANK_PATTERN,
        "description": desc,
    }


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit]


def _when(value: object) -> str:
    """ISO timestamp -> 'YYYY-MM-DD HH:MM' in the configured zone; '-' when missing or unreadable."""
    from app.lms.format import LOCAL_TZ

    if not isinstance(value, str) or not value.strip():
        return "-"
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return value[:16]
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%d %H:%M")
    return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M") + f" {tz_label()}"


def _bank_arg(args: dict) -> str | None:
    bank = args.get("bank")
    if bank is None:
        return None
    bank = str(bank).strip()
    return bank if is_valid_bank_id(bank) else ""


def _with_banks(message: str, reader: object) -> str:
    """Append the known bank names (from cache, no network) so the model can pick one."""
    banks = getattr(reader, "cached_banks", None)
    if not banks:
        return message
    return f"{message} Bank yang ada: {', '.join(list(banks)[:12])}."


def _error_text(exc: Exception, reader: object = None) -> str:
    log.warning("memory tool failed: %s", type(exc).__name__)
    if isinstance(exc, BankNotAllowed):
        return _with_banks(ERR_BANK_NOT_ALLOWED, reader)
    if isinstance(exc, BankNotFound):
        return _with_banks(ERR_BANK_NOT_FOUND, reader)
    return ERR_DOWN


def build_memory_tools(reader: HindsightReader, writer: HindsightWriter) -> list[Tool]:
    async def banks_handler(ctx: ToolContext, args: dict) -> str:
        try:
            banks = await reader.discover_banks()
        except (HindsightError, BankNotAllowed) as exc:
            return _error_text(exc, reader)
        if not banks:
            return "Belum ada bank memori."
        return ", ".join(banks)

    async def recall_handler(ctx: ToolContext, args: dict) -> str:
        query = str(args.get("query", "")).strip()
        if not query:
            return "Error: query kosong."
        bank = _bank_arg(args)
        if bank == "":
            return ERR_BANK_INVALID
        try:
            if bank is None:
                targets = list(await reader.discover_banks())
            else:
                reader.assert_bank_allowed(bank)
                targets = [bank]
            retrieval = await retrieve_banks(query, reader, targets)
        except (HindsightError, BankNotAllowed) as exc:
            return _error_text(exc, reader)
        if retrieval.status == "hindsight_down":
            return ERR_DOWN
        if retrieval.status == "bank_not_allowed":
            return _with_banks(ERR_BANK_NOT_ALLOWED, reader)
        lines = []
        for _bank, fact in retrieval.facts:
            line = _cut(fact.text, FACT_LINE_CHARS - 2)
            if line:
                lines.append(f"- {line}")
            if len(lines) >= MAX_FACTS:
                break
        return "\n".join(lines) if lines else NO_MATCH

    async def overview_handler(ctx: ToolContext, args: dict) -> str:
        bank = _bank_arg(args)
        if not bank:
            return ERR_BANK_INVALID
        topic = " ".join(str(args.get("topic") or "").split())[:200]
        try:
            reader.assert_bank_allowed(bank)
            if bank not in await reader.discover_banks():
                if getattr(reader, "discovery_degraded", False):
                    return ERR_DOWN
                return _with_banks(ERR_BANK_NOT_ALLOWED, reader)
        except (HindsightError, BankNotAllowed) as exc:
            return _error_text(exc, reader)

        async def guarded(coro: Any) -> Any:
            """Result, or None when the call failed or timed out (never raises)."""
            try:
                return await asyncio.wait_for(coro, OVERVIEW_STEP_TIMEOUT)
            except Exception as exc:  # noqa: BLE001 - each source is best effort
                log.warning("memory_overview step failed: %s", type(exc).__name__)
                return None

        topic_variants = (
            [topic, f"update terakhir {topic}"] if topic else []
        )
        models, docs, *topic_recalls = await asyncio.gather(
            guarded(reader.mental_models(bank, OVERVIEW_MODELS * 2)),
            guarded(reader.recent_documents(bank, OVERVIEW_DOCS)),
            *(guarded(retrieve_banks(v, reader, [bank])) for v in topic_variants),
        )
        usable = [m for m in (models or []) if str(m.get("content") or "").strip()]
        usable.sort(key=lambda m: str(m.get("last_refreshed_at") or ""), reverse=True)
        usable = usable[:OVERVIEW_MODELS]
        fresh = any(not m.get("is_stale") for m in usable)

        parts: list[str] = []
        for m in usable:
            state = "stale, ada memori baru setelahnya" if m.get("is_stale") else "segar"
            when = _when(m.get("last_refreshed_at"))
            name = _cut(str(m.get("name") or "tanpa nama"), 80)
            body = _cut(" ".join(str(m.get("content")).split()), OVERVIEW_MODEL_CHARS)
            parts.append(f"Mental model \"{name}\" ({state}, diperbarui {when}):\n{body}")

        doc_items = docs or []
        if doc_items:
            lines = []
            for d in doc_items[:OVERVIEW_DOCS]:
                tags = ", ".join(str(x) for x in (d.get("tags") or [])[:4])
                lines.append(
                    f"- {_when(d.get('updated_at'))} | {_cut(str(d.get('id') or ''), 80)}"
                    + (f" | {tags}" if tags else "")
                )
            parts.append("Dokumen terbaru (urut waktu update):\n" + "\n".join(lines))
            if not fresh:
                pulled = await asyncio.gather(
                    *(
                        guarded(reader.document_text(bank, str(d.get("id"))))
                        for d in doc_items[:OVERVIEW_DOC_PULL]
                        if d.get("id")
                    )
                )
                for d, text in zip(doc_items, pulled):
                    excerpt = _cut(" ".join((text or "").split()), OVERVIEW_DOC_CHARS)
                    if excerpt:
                        parts.append(f"Isi dokumen {_cut(str(d.get('id')), 80)}:\n{excerpt}")

        recalls = [r for r in topic_recalls if r is not None]
        if not parts and not topic:
            # Nothing curated yet: fall back to a few broad recalls.
            variants = ["terbaru", "update terakhir fitur", "status", "keputusan perubahan"]
            recalls = [
                r
                for r in await asyncio.gather(
                    *(guarded(retrieve_banks(v, reader, [bank])) for v in variants)
                )
                if r is not None
            ]
        lines = []
        seen: set[str] = set()
        for retrieval in recalls:
            for _bank, fact in retrieval.facts:
                line = _cut(fact.text, FACT_LINE_CHARS - 2)
                if line and line not in seen:
                    seen.add(line)
                    lines.append(f"- {line}")
        lines = lines[:OVERVIEW_MAX_LINES]
        if lines:
            heading = f"Fakta terkait '{topic}':" if topic else "Fakta terkait:"
            parts.append(heading + "\n" + "\n".join(lines))
        if not parts:
            if models is None and docs is None and all(
                r.status == "hindsight_down" for r in recalls
            ):
                return ERR_DOWN
            return NO_OVERVIEW
        return "\n\n".join(parts)[:OVERVIEW_MAX_CHARS]

    async def reflect_handler(ctx: ToolContext, args: dict) -> str:
        query = str(args.get("query", "")).strip()
        bank = _bank_arg(args)
        if not query:
            return "Error: query kosong."
        if not bank:
            return ERR_BANK_INVALID
        try:
            return await reader.reflect(bank, query)
        except (HindsightError, BankNotAllowed) as exc:
            return _error_text(exc, reader)

    async def retain_handler(ctx: ToolContext, args: dict) -> str:
        content = str(args.get("content", "")).strip()
        bank = _bank_arg(args)
        if not bank:
            return ERR_BANK_INVALID
        if not (1 <= len(content) <= RETAIN_MAX_CHARS):
            return f"Error: isi harus 1 sampai {RETAIN_MAX_CHARS} karakter."
        context = args.get("context")
        context = str(context).strip() if context else None
        try:
            await writer.retain(bank, content, context)
        except (HindsightError, BankNotAllowed) as exc:
            return _error_text(exc, reader)
        return f"Tersimpan di bank {bank}."

    return [
        Tool(
            name="memory_banks",
            description=(
                DOMAIN + " Daftar bank yang tersedia (dipisah koma). Panggil dulu bila "
                "ragu nama bank." + NOT_FOR
            ),
            schema={
                "type": "object",
                "properties": {
                    "note": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Opsional, tidak dipakai.",
                    }
                },
            },
            risk=Risk.READ,
            handler=banks_handler,
            status=copy.STATUS_MEMORY,
            group="memory",
        ),
        Tool(
            name="memory_recall",
            description=(
                DOMAIN + " Cari fakta di memori pengguna. Tanpa bank, semua bank dicari. "
                "Maksimal 12 fakta. Bila kosong, hasilnya memberi saran langkah berikutnya."
                + NOT_FOR
            ),
            schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 500,
                        "description": "Pertanyaan atau kata kunci pencarian.",
                    },
                    "bank": _bank_prop("Opsional: batasi pencarian ke satu bank."),
                },
                "required": ["query"],
            },
            risk=Risk.READ,
            handler=recall_handler,
            status=copy.STATUS_MEMORY,
            group="memory",
        ),
        Tool(
            name="memory_overview",
            description=(
                "Ringkasan, perkembangan, dan fitur terbaru dari SATU bank " + DOMAIN
                + " Membaca Mental Model yang sudah tersintesis dan dokumen terbaru "
                "(urut waktu update), jadi cepat dan terkini. Pakai langsung tanpa "
                "bertanya kata kunci ke pengguna; topic opsional menambah fakta relevan. Bukan untuk file (pakai mcp_*) dan bukan untuk "
                "tugas atau deadline (pakai lms_*)."
            ),
            schema={
                "type": "object",
                "properties": {
                    "bank": _bank_prop("Bank yang diringkas."),
                    "topic": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Opsional: topik untuk mempersempit ringkasan.",
                    },
                },
                "required": ["bank"],
            },
            risk=Risk.READ,
            handler=overview_handler,
            status=copy.STATUS_MEMORY,
            group="memory",
        ),
        Tool(
            name="memory_reflect",
            description=(
                DOMAIN + " Minta memori merangkum dan menalar satu bank untuk pertanyaan "
                "tertentu. Lebih lambat dari memory_recall." + NOT_FOR
            ),
            schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 500,
                        "description": "Pertanyaan yang ingin dijawab dari memori.",
                    },
                    "bank": _bank_prop("Bank yang direfleksikan."),
                },
                "required": ["query", "bank"],
            },
            risk=Risk.READ,
            handler=reflect_handler,
            status=copy.STATUS_MEMORY,
            group="memory",
        ),
        Tool(
            name="memory_retain",
            description=(
                DOMAIN + " Simpan satu fakta baru (hanya menambah, tidak menimpa). "
                "Simpan hanya bila pengguna meminta atau jelas ingin diingat. "
                "Setelah menyimpan, sebutkan nama bank tujuan kepada pengguna. "
                "Bukan untuk menyimpan file (pakai drive_upload atau mcp_write_file) dan bukan "
                "untuk tugas atau deadline kuliah (pakai lms_*)."
            ),
            schema={
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": RETAIN_MAX_CHARS,
                        "description": "Isi yang disimpan, 1 sampai 4000 karakter.",
                    },
                    "bank": _bank_prop("Bank tujuan, harus bank yang sudah ada."),
                    "context": {
                        "type": "string",
                        "maxLength": 200,
                        "description": "Opsional: konteks singkat, maksimal 200 karakter.",
                    },
                },
                "required": ["content", "bank"],
            },
            risk=Risk.WRITE,
            handler=retain_handler,
            status=copy.STATUS_MEMORY,
            describe=lambda a: f"Simpan ke bank {a.get('bank', '?')}",
            group="memory",
        ),
    ]
