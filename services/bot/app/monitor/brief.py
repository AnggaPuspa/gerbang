"""Morning brief (non-LLM) with an optional read-only GitHub open PR summary."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from app import texts
from app.monitor.bridge import BridgeReport, read_bridge
from app.store import DayCounts
from app.tz import LOCAL_TZ

logger = logging.getLogger(__name__)


GITHUB_API = "https://api.github.com"
GITHUB_TIMEOUT_SECONDS = 10.0
MAX_LINES = 15
MAX_PRS_PER_REPO = 2
MAX_TITLE_CHARS = 60


@dataclass(frozen=True)
class RepoPRs:
    """Open PRs for one repo. ``prs is None`` means GitHub was unavailable."""

    repo: str
    prs: tuple[tuple[int, str], ...] | None = None


async def fetch_open_prs(
    token: str, repos: tuple[str, ...], client: httpx.AsyncClient | None = None
) -> list[RepoPRs]:
    """Read-only GET of open PRs per repo. Never raises; never logs the token."""
    if not token or not repos:
        return []
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    own = client is None
    http = client or httpx.AsyncClient(timeout=GITHUB_TIMEOUT_SECONDS)
    results: list[RepoPRs] = []
    try:
        for repo in repos:
            try:
                resp = await http.get(
                    f"{GITHUB_API}/repos/{repo}/pulls",
                    params={"state": "open", "per_page": 30},
                    headers=headers,
                )
                resp.raise_for_status()
                items = resp.json()
                prs = tuple((int(i["number"]), str(i["title"])) for i in items)
                results.append(RepoPRs(repo, prs))
            except Exception as exc:  # any failure -> mark this repo unavailable
                logger.warning("github fetch failed for %s: %s", repo, type(exc).__name__)
                results.append(RepoPRs(repo, None))
    finally:
        if own:
            await http.aclose()
    return results


def _short(title: str) -> str:
    title = " ".join(title.split())
    return title if len(title) <= MAX_TITLE_CHARS else title[: MAX_TITLE_CHARS - 1] + "…"


def format_brief(
    now: datetime,
    today: DayCounts | None,
    yesterday: DayCounts | None,
    bridge: BridgeReport | None,
    github: list[RepoPRs] | None = None,
    header_suffix: str = "",
) -> str:
    local = now.astimezone(LOCAL_TZ)
    lines = [texts.BRIEF_HEADER.format(date=f"{local.day} {texts.STATUS_MONTHS[local.month - 1]} {local.year}") + header_suffix]

    if today is None or yesterday is None:
        lines.append(texts.BRIEF_CAPTURES_UNREADABLE)
    else:
        lines.append(
            texts.BRIEF_CAPTURES.format(yesterday=yesterday.captured, today=today.captured)
        )

    if bridge is not None and bridge.readable:
        stuck = len(bridge.stuck)
        pending, failed = bridge.pending_total, bridge.failed_total
        if pending or failed or stuck:
            lines.append(
                texts.BRIEF_INGEST_WARNING.format(pending=pending, failed=failed, stuck=stuck)
            )
    elif bridge is not None:
        lines.append(texts.BRIEF_INGEST_WARNING.format(pending="?", failed="?", stuck="?"))

    if github:
        lines.append(texts.BRIEF_GITHUB_HEADER)
        for item in github:
            if item.prs is None:
                lines.append(texts.BRIEF_GITHUB_REPO_UNAVAILABLE.format(repo=item.repo))
                continue
            lines.append(texts.BRIEF_GITHUB_REPO.format(repo=item.repo, count=len(item.prs)))
            for number, title in item.prs[:MAX_PRS_PER_REPO]:
                lines.append(texts.BRIEF_GITHUB_REPO_PR.format(number=number, title=_short(title)))
            extra = len(item.prs) - MAX_PRS_PER_REPO
            if extra > 0:
                lines.append(texts.BRIEF_GITHUB_REPO_MORE.format(count=extra))

    return "\n".join(lines[:MAX_LINES])


async def build_morning_brief(
    *,
    settings,
    store,
    now: datetime | None = None,
    http_client: httpx.AsyncClient | None = None,
    header_suffix: str = "",
) -> str:
    """Collect every source independently and format the brief."""
    current = (now or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ)

    try:
        today = store.count_captures_on(current.date())
        yesterday = store.count_captures_on(current.date() - timedelta(days=1))
    except Exception as exc:
        logger.warning("brief captures failed: %s", type(exc).__name__)
        today = yesterday = None

    try:
        if settings.bridge_db_path:
            bridge = await asyncio.to_thread(
                read_bridge, settings.bridge_db_path, settings.ingest_stuck_minutes
            )
        else:  # gerbang-drive not deployed: nothing to report
            bridge = BridgeReport()
    except Exception as exc:
        logger.warning("brief bridge failed: %s", type(exc).__name__)
        bridge = None

    github = await fetch_open_prs(settings.github_token, settings.github_repos, http_client)
    return format_brief(current, today, yesterday, bridge, github, header_suffix)


async def send_morning_brief(bot, *, settings, store) -> None:
    """Scheduler entry point: build and send the brief to the allowed user.

    Failures are logged (type only) and never propagate into the scheduler.
    """
    try:
        text = await build_morning_brief(settings=settings, store=store)
        await bot.send_message(chat_id=settings.allowed_user_id, text=text)
    except Exception as exc:
        logger.error("morning brief failed: %s", type(exc).__name__)
