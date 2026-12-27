"""/status handler (non-LLM).

Every data source is read independently. A source that fails is shown as
``tidak terbaca`` while the others are still reported.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime

from telegram import Update
from telegram.ext import ContextTypes

from app import texts
from app.ai.openrouter import RouterStatus
from app.monitor.bridge import BANKS, BridgeReport, read_bridge
from app.monitor.health import CheckResult, check_hindsight_health, check_http_health
from app.store import DayCounts
from app.tz import LOCAL_TZ

logger = logging.getLogger(__name__)




@dataclass(frozen=True)
class StatusData:
    """Collected status. ``None`` for a field means that source was unreadable."""

    now: datetime
    captures: DayCounts | None = None
    hindsight: CheckResult | None = None
    drive: CheckResult | None = None
    bridge: BridgeReport | None = None  # None or not readable -> tidak terbaca
    router: RouterStatus | None = None
    drive_enabled: bool = True  # False when gerbang-drive is not configured


def _format_time(now: datetime) -> str:
    local = now.astimezone(LOCAL_TZ)
    month = texts.STATUS_MONTHS[local.month - 1]
    return f"{local.day} {month} {local.year}, {local:%H:%M}"


def _health_line(result: CheckResult | None, ok: str, bad: str, unreadable: str) -> str:
    if result is None:
        return unreadable
    return ok if result.ok else bad


def format_status(data: StatusData) -> str:
    lines = [texts.STATUS_HEADER.format(datetime=_format_time(data.now))]

    if data.captures is None:
        lines.append(texts.STATUS_CAPTURES_UNREADABLE)
    else:
        lines.append(
            texts.STATUS_CAPTURES.format(
                captured=data.captures.captured, deleted=data.captures.deleted
            )
        )

    lines.append(
        _health_line(
            data.hindsight,
            texts.STATUS_HINDSIGHT_OK,
            texts.STATUS_HINDSIGHT_BAD,
            texts.STATUS_HINDSIGHT_UNREADABLE,
        )
    )
    if not data.drive_enabled:
        lines.append(texts.STATUS_DRIVE_OFF)
    else:
        lines.append(
            _health_line(
                data.drive,
                texts.STATUS_DRIVE_OK,
                texts.STATUS_DRIVE_BAD,
                texts.STATUS_DRIVE_UNREADABLE,
            )
        )
        bridge = data.bridge
        for bank in reversed(BANKS):  # notes first, as in the design
            if bridge is None or not bridge.readable:
                lines.append(texts.STATUS_INGEST_UNREADABLE.format(bank=bank))
                continue
            stuck = sum(1 for p in bridge.stuck if p.bank_id == bank)
            lines.append(
                texts.STATUS_INGEST.format(
                    bank=bank,
                    pending=bridge.count(bank, "pending"),
                    stuck=stuck,
                    failed=bridge.count(bank, "error"),
                )
            )

    router = data.router
    if router is None:
        lines.append(texts.STATUS_OPENROUTER_UNREADABLE)
    elif not router.configured:
        lines.append(texts.STATUS_OPENROUTER_NOT_CONFIGURED)
    else:
        lines.append(
            texts.STATUS_OPENROUTER.format(
                healthy=router.healthy_keys,
                total=router.total_keys,
                model=router.last_success_model or texts.STATUS_NO_MODEL_YET,
            )
        )
    return "\n".join(lines)


async def _safe(name: str, coro):
    """Await ``coro``; return None (and log the error type) on any failure."""
    try:
        return await coro
    except Exception as exc:  # a failing source must not hide the others
        logger.warning("status source %s failed: %s", name, type(exc).__name__)
        return None


async def collect_status(
    *, settings, store, hindsight, router, now: datetime | None = None
) -> StatusData:
    current = (now or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ)

    async def captures() -> DayCounts:
        return store.count_captures_on(current.date())

    async def bridge() -> BridgeReport:
        return await asyncio.to_thread(
            read_bridge, settings.bridge_db_path, settings.ingest_stuck_minutes
        )

    async def router_status() -> RouterStatus:
        return router.status()

    async def nothing() -> None:
        return None

    drive_on = bool(settings.drive_mcp_health_url or settings.bridge_db_path)
    cap, hs, drive, br, rt = await asyncio.gather(
        _safe("captures", captures()),
        _safe("hindsight", check_hindsight_health(hindsight)),
        _safe(
            "drive_mcp",
            check_http_health("drive_mcp", settings.drive_mcp_health_url)
            if settings.drive_mcp_health_url
            else nothing(),
        ),
        _safe("bridge", bridge() if settings.bridge_db_path else nothing()),
        _safe("router", router_status()),
    )
    return StatusData(
        now=current, captures=cap, hindsight=hs, drive=drive, bridge=br, router=rt,
        drive_enabled=drive_on,
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Telegram handler. Expects ``settings``, ``store``, ``hindsight``, ``router`` in bot_data."""
    if update.effective_message is None:
        return
    # Lazy imports: the hub imports this module for collect_status/format_status.
    from app.ui.nav import send_screen
    from app.ui.status_hub import build_status_screen

    scr = await build_status_screen(context.application.bot_data)
    await send_screen(update.effective_message, scr)
