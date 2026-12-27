"""Cross-tool behavior rules, kept in one place so they are easy to audit.

These rules apply to the model's behavior across turns, not to one tool, so they live
here and are rendered into the chat system prompt. Tool output strings carry data and
tool-specific guidance only, never these rules. Rules about one tool belong in that
tool's description.
"""
from __future__ import annotations

from app.i18n import t


def _rules() -> tuple[str, ...]:
    return (t("prompts.NO_SEND_BACK"), t("prompts.ATTACHMENT_LIST"), t("prompts.MULTI_FILE"))


def render() -> str:
    """The behavior section of the chat system prompt."""
    return t("prompts.BEHAVIOR_TITLE") + "\n" + "\n".join(f"- {r}" for r in _rules())
