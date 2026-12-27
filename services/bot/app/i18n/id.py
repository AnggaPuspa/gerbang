"""The ``id`` message catalog (see app/i18n/parts)."""
from __future__ import annotations

from app.i18n.collect import collect
from app.i18n.parts import (
    agent_id,
    drive_id,
    prompts_id,
    texts_id,
    ui_id,
    uploads_id,
)

MESSAGES = {
    **collect("texts", texts_id),
    **collect("agent", agent_id),
    **collect("ui", ui_id),
    **collect("drive", drive_id),
    **collect("prompts", prompts_id),
    **collect("uploads", uploads_id),
}
