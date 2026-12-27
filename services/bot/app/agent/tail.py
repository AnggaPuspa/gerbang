"""The dynamic tail: what changes every turn, added to the end of the user message.

The system message and the tool list stay byte-identical between turns so the provider
prefix cache keeps working. The current time (configured zone, with weekday) and the one-line
service status go here instead. The tail is added once, to the request text of the
first user message of a turn. It is never stored in the chat context and never
repeated inside the agent loop. The session attachment list is already part of the
request text (app/agent/attachment_list.py) and so also sits at the end of the context.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.agent.prompts import format_local
from app.i18n import t


def _state(on: bool) -> str:
    return t("prompts.STATE_ON" if on else "prompts.STATE_OFF")


def services_line(bot_data: Any, registry: Any) -> str:
    """One line on which services exist right now; empty when it cannot be read."""
    try:
        data = bot_data if isinstance(bot_data, dict) else {}
        sync = data.get("lms_sync")
        lms = sync is not None and getattr(sync, "client", None) is not None
        names = registry.names() if registry is not None else []
        mcp = sum(1 for n in names if n.startswith("mcp_"))
        return t(
            "prompts.SERVICES_LINE",
            lms=_state(lms),
            mcp=t("prompts.MCP_TOOLS", count=mcp) if mcp else t("prompts.MCP_NONE"),
            send=_state("drive_send" in names),
            upload=_state("drive_upload" in names),
        )
    except Exception:  # noqa: BLE001 - the status line is optional
        return ""


def build_tail(now: datetime, bot_data: Any, registry: Any) -> str:
    """Text appended to the first user message: current time and service status."""
    lines = [t("prompts.TAIL_HEADER"), f"{t('prompts.NOW_LABEL')}: {format_local(now)}."]
    status = services_line(bot_data, registry)
    if status:
        lines.append(status)
    return "\n\n" + "\n".join(lines)
