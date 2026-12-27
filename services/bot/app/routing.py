"""Pure message routing. No Telegram, SQLite or clock access lives here."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class MessageKind(Enum):
    TEXT = "text"
    CAPTION_ONLY = "caption_only"
    VOICE = "voice"
    AUDIO = "audio"
    PHOTO = "photo"
    IMAGE_DOCUMENT = "image_document"
    DOCUMENT_SUBMIT = "document_submit"  # any document whose caption asks to submit it
    DOCUMENT_FILE = "document_file"  # non-image document without a submit caption
    OTHER = "other"


class ReplyTarget(Enum):
    NONE = "none"
    QUIZ = "quiz"
    EDIT_PROMPT = "edit_prompt"
    UI_PROMPT = "ui_prompt"
    ANSWER_ACTIVE = "answer_active"
    ANSWER_ENDED = "answer_ended"
    OTHER = "other"


class Route(Enum):
    COMMAND = "command"
    QUIZ_ANSWER = "quiz_answer"
    ROUTINE_INPUT = "routine_input"
    UI_INPUT = "ui_input"
    FOLLOWUP = "followup"
    REOPEN = "reopen"
    CAPTURE = "capture"
    UNSUPPORTED = "unsupported"
    AGENT = "agent"


@dataclass(frozen=True, slots=True)
class MessageFacts:
    kind: MessageKind
    starts_with_slash: bool  # only meaningful for TEXT
    is_forward: bool
    url_only: bool  # text holds only URLs and whitespace
    reply_target: ReplyTarget
    session_active: bool
    agent_enabled: bool = False  # last, defaulted: older callers stay valid
    voice_to_agent: bool = False  # MEDIA_VOICE_TO_AGENT on and the media worker ready


_CAPTURABLE = frozenset(
    {
        MessageKind.TEXT,
        MessageKind.CAPTION_ONLY,
        MessageKind.VOICE,
        MessageKind.AUDIO,
        MessageKind.PHOTO,
        MessageKind.IMAGE_DOCUMENT,
        MessageKind.DOCUMENT_SUBMIT,
    }
)


def decide_route(f: MessageFacts) -> Route:
    """Return the route for a message. Rules are evaluated in a fixed order."""
    if (
        f.kind in (MessageKind.DOCUMENT_SUBMIT, MessageKind.DOCUMENT_FILE)
        and f.agent_enabled
        and f.reply_target is ReplyTarget.NONE
        and not f.is_forward
    ):
        return Route.AGENT
    if f.kind is MessageKind.TEXT:
        if f.starts_with_slash:
            return Route.COMMAND
        if f.reply_target is ReplyTarget.QUIZ:
            return Route.QUIZ_ANSWER
        if f.reply_target is ReplyTarget.EDIT_PROMPT:
            return Route.ROUTINE_INPUT
        if f.reply_target is ReplyTarget.UI_PROMPT:
            return Route.UI_INPUT
        if f.reply_target is ReplyTarget.ANSWER_ACTIVE:
            return Route.FOLLOWUP
        if f.reply_target is ReplyTarget.ANSWER_ENDED:
            return Route.REOPEN
        if (
            f.agent_enabled
            and f.reply_target is ReplyTarget.NONE
            and not f.is_forward
            and not f.url_only
        ):
            return Route.AGENT
        if (
            f.reply_target is ReplyTarget.NONE
            and f.session_active
            and not f.is_forward
            and not f.url_only
        ):
            return Route.FOLLOWUP
    if (
        f.kind in (MessageKind.PHOTO, MessageKind.IMAGE_DOCUMENT)
        and f.agent_enabled
        and f.reply_target is ReplyTarget.NONE
    ):
        return Route.AGENT
    if (
        f.kind in (MessageKind.VOICE, MessageKind.AUDIO)
        and f.agent_enabled
        and f.voice_to_agent
        and f.reply_target is ReplyTarget.NONE
        and not f.is_forward
    ):
        return Route.AGENT
    if f.kind in _CAPTURABLE:
        return Route.CAPTURE
    return Route.UNSUPPORTED
