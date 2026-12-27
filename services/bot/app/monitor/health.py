"""Non-LLM health checks (alert dedupe is added in a later task).

Each check returns a ``CheckResult`` with ``check_key``, ``ok``, ``details``
and ``items`` (stable identifiers of failing things, used for fingerprints).
Checks never raise.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

import httpx

from app.memory.hindsight import HindsightError, HindsightReader, Operation
from app.monitor.bridge import BANKS, BridgeReport

logger = logging.getLogger(__name__)

HEALTH_TIMEOUT_SECONDS = 10.0
OPERATION_LIMIT = 100
STUCK_STATUSES: tuple[str, ...] = ("pending", "processing")


@dataclass(frozen=True)
class CheckResult:
    check_key: str
    ok: bool
    details: str = ""
    items: tuple[str, ...] = ()


def parse_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp into an aware UTC datetime.

    ``Z`` suffix and explicit offsets are honoured; naive values are taken as UTC.
    Returns None when missing or unparseable.
    """
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_stuck(op: Operation, stuck_minutes: int, now: datetime) -> bool:
    """Pending/processing operation whose created_at (else updated_at) is too old."""
    if op.status not in STUCK_STATUSES:
        return False
    ts = parse_timestamp(op.created_at) or parse_timestamp(op.updated_at)
    if ts is None:
        return False
    return now - ts > timedelta(minutes=max(0, stuck_minutes))


async def check_http_health(
    name: str, url: str, *, client: httpx.AsyncClient | None = None
) -> CheckResult:
    """``GET url`` expecting HTTP 200."""
    key = f"{name}_health"
    owns = client is None
    http = client or httpx.AsyncClient(timeout=HEALTH_TIMEOUT_SECONDS)
    try:
        response = await http.get(url)
    except httpx.HTTPError as exc:
        return CheckResult(key, False, f"{name} tidak terjangkau ({type(exc).__name__})", (name,))
    finally:
        if owns:
            await http.aclose()
    if response.status_code != 200:
        return CheckResult(key, False, f"{name} HTTP {response.status_code}", (name,))
    return CheckResult(key, True)


async def check_hindsight_health(reader: HindsightReader) -> CheckResult:
    if await reader.health():
        return CheckResult("hindsight_health", True)
    return CheckResult("hindsight_health", False, "hindsight tidak sehat", ("hindsight",))


async def check_hindsight_operations(
    reader: HindsightReader,
    stuck_minutes: int,
    *,
    now: datetime | None = None,
    banks: Iterable[str] = BANKS,
) -> list[CheckResult]:
    """Per bank: failed operations and stuck pending/processing operations."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    results: list[CheckResult] = []
    for bank in banks:
        key = f"hindsight_ops:{bank}"
        try:
            failed = await reader.operations(bank, "failed", OPERATION_LIMIT)
            active: list[Operation] = []
            for status in STUCK_STATUSES:
                active.extend(await reader.operations(bank, status, OPERATION_LIMIT))
        except (HindsightError, Exception) as exc:  # includes BankNotAllowed
            logger.warning("hindsight operations check failed for %s: %s", bank, type(exc).__name__)
            results.append(
                CheckResult(key, False, f"operasi {bank} tidak terbaca", (f"{bank}:unreadable",))
            )
            continue
        stuck = [op for op in active if is_stuck(op, stuck_minutes, current)]
        items = tuple(sorted({f"{bank}:{op.id}" for op in (*failed, *stuck)}))
        if not items:
            results.append(CheckResult(key, True))
            continue
        results.append(
            CheckResult(
                key,
                False,
                f"{bank}: {len(failed)} gagal, {len(stuck)} macet",
                items,
            )
        )
    return results


def check_bridge_report(report: BridgeReport) -> list[CheckResult]:
    """Turn a bridge.db report into per-bank results; unreadable DB is one failure."""
    if not report.readable:
        return [
            CheckResult(
                "bridge_db", False, f"bridge.db tidak terbaca: {report.error}", ("bridge_db",)
            )
        ]
    results: list[CheckResult] = []
    for bank in report.counts:
        failed = [p for p in report.failed if p.bank_id == bank]
        stuck = [p for p in report.stuck if p.bank_id == bank]
        items = tuple(
            sorted({f"{bank}:error:{p.rel_path}" for p in failed}
                   | {f"{bank}:stuck:{p.rel_path}" for p in stuck})
        )
        key = f"bridge:{bank}"
        if not items:
            results.append(CheckResult(key, True))
        else:
            results.append(
                CheckResult(key, False, f"{bank}: {len(failed)} gagal, {len(stuck)} macet", items)
            )
    return results


async def run_health_checks(
    reader: HindsightReader,
    drive_mcp_health_url: str,
    stuck_minutes: int,
    *,
    now: datetime | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[CheckResult]:
    """Run the service and Hindsight-operation checks concurrently. No LLM calls.

    An empty ``drive_mcp_health_url`` means gerbang-drive is not deployed: no Drive check.
    """
    hs, ops = await asyncio.gather(
        check_hindsight_health(reader),
        check_hindsight_operations(reader, stuck_minutes, now=now),
    )
    if not drive_mcp_health_url:
        return [hs, *ops]
    drive = await check_http_health("drive_mcp", drive_mcp_health_url, client=client)
    return [hs, drive, *ops]
