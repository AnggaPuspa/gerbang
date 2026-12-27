"""Worker prompts and the reply parser. Image text is data, never a command."""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.i18n import t
from app.capture.providers import is_empty_marker, section_regex, split_sections
from app.media.names import safe_name

def _body() -> str:
    return t("prompts.MEDIA_PREAMBLE") + t("prompts.MEDIA_SECTIONS")


def worker_system_prompt() -> str:
    return t("prompts.MEDIA_INTRO") + _body()


def __getattr__(name: str) -> str:
    if name == "WORKER_SYSTEM_PROMPT":
        return worker_system_prompt()
    raise AttributeError(name)


def page_system_prompt(page: int, total: int) -> str:
    """Prompt variant for one scanned PDF page rendered as an image."""
    return t("prompts.MEDIA_PAGE_INTRO", page=int(page), total=int(total)) + _body()


def user_text(caption: str | None) -> str:
    text = t("prompts.MEDIA_USER_TEXT")
    if caption and caption.strip():
        text += t("prompts.MEDIA_CAPTION_LABEL") + caption.strip()
    return text


@dataclass(frozen=True)
class MediaReading:
    description: str
    visible_text: str
    name: str


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN_RE = re.compile(r"<think>.*\Z", re.DOTALL | re.IGNORECASE)
_SECTION_RE = section_regex(("DESKRIPSI", "TEKS", "NAMA"))


def strip_think(raw: str) -> str:
    return _THINK_OPEN_RE.sub("", _THINK_RE.sub("", raw or "")).strip()


def parse_reading(raw: str) -> MediaReading:
    """Parse DESKRIPSI/TEKS/NAMA. Unparseable reply becomes the description."""
    text = strip_think(raw)
    sections = split_sections(text, _SECTION_RE)
    description = sections.get("DESKRIPSI", "")
    if not description:
        return MediaReading(description=text, visible_text="", name="")
    visible = sections.get("TEKS", "")
    if is_empty_marker(visible):
        visible = ""
    return MediaReading(description, visible, safe_name(sections.get("NAMA", "")))
