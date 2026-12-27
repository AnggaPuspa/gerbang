"""The ``en`` message catalog (see app/i18n/parts)."""
from __future__ import annotations

from app.i18n.collect import collect
from app.i18n.parts import (
    agent_en,
    drive_en,
    prompts_en,
    texts_en,
    ui_en,
    uploads_en,
)

MESSAGES = {
    **collect("texts", texts_en),
    **collect("agent", agent_en),
    **collect("ui", ui_en),
    **collect("drive", drive_en),
    **collect("prompts", prompts_en),
    **collect("uploads", uploads_en),
}
