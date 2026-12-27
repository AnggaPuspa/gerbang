"""Adapted from gerbang-bot app/lms/html_text.py.

Moodle HTML to safe plain text, for model-visible assignment instructions.

Output is plain text only. Angle brackets from the input are never re-emitted,
scripts and styles are dropped, and input size and nesting depth are bounded.
Nothing here logs content.
"""
from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urlsplit

MAX_INPUT_CHARS = 200_000
MAX_DEPTH = 100
MAX_URL_CHARS = 200
MAX_ALT_CHARS = 40
TRUNCATED_MARKER = "[... dipotong, teks lengkap ada di halaman tugas]"

_DROP = frozenset({"script", "style", "template", "iframe", "object", "svg", "noscript", "head"})
_VOID = frozenset({"br", "hr", "img", "input", "meta", "link", "wbr", "col", "area", "base", "embed"})
_BLOCK = frozenset({
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "ul", "ol", "li",
    "blockquote", "pre", "section", "article", "header", "footer", "dl", "dt", "dd",
})
_SECRET_QUERY = re.compile(r"token|key|secret|pass|auth|sig|session|sesskey", re.IGNORECASE)
_WS_RE = re.compile(r"[ \t\u00a0]+")
_BLANKS_RE = re.compile(r"\n{3,}")


def _safe_url(href: str) -> str:
    href = (href or "").strip()
    if not href or len(href) > MAX_URL_CHARS:
        return ""
    try:
        parts = urlsplit(href)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username:
        return ""
    if _SECRET_QUERY.search(parts.query) or _SECRET_QUERY.search(parts.fragment):
        return ""
    return href


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.depth = 0
        self.skip_tag = ""
        self.skip_depth = 0
        self.lists: list[list] = []  # [kind, counter]
        self.link: str | None = None
        self.link_start = 0
        self.stopped = False

    def _newline(self) -> None:
        self.out.append("\n")

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if self.stopped:
            return
        if self.skip_tag:
            if tag == self.skip_tag:
                self.skip_depth += 1
            return
        if tag in _DROP:
            self.skip_tag, self.skip_depth = tag, 1
            return
        if tag not in _VOID:
            self.depth += 1
            if self.depth > MAX_DEPTH:
                self.stopped = True
                return
        self._open(tag, dict(attrs))

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        if self.stopped or self.skip_tag:
            return
        if tag in _DROP:
            return
        self._open(tag, dict(attrs))

    def _open(self, tag: str, attrs: dict) -> None:
        if tag == "br":
            self._newline()
        elif tag in ("ul", "ol"):
            self._newline()
            self.lists.append([tag, 0])
        elif tag == "li":
            self._newline()
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out.append(f"{self.lists[-1][1]}. ")
            else:
                self.out.append("- ")
        elif tag in _BLOCK:
            self._newline()
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "img":
            alt = " ".join(str(attrs.get("alt") or "").split())
            self.out.append(f"[gambar: {alt}]" if alt and len(alt) <= MAX_ALT_CHARS else "[gambar]")
        elif tag == "a":
            self.link = _safe_url(str(attrs.get("href") or ""))
            self.link_start = len(self.out)

    def handle_endtag(self, tag: str) -> None:
        if self.stopped:
            return
        if self.skip_tag:
            if tag == self.skip_tag:
                self.skip_depth -= 1
                if self.skip_depth <= 0:
                    self.skip_tag, self.skip_depth = "", 0
            return
        if tag not in _VOID:
            self.depth = max(0, self.depth - 1)
        if tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._newline()
        elif tag in _BLOCK:
            self._newline()
        elif tag == "a" and self.link is not None:
            shown = "".join(self.out[self.link_start:]).strip()
            if self.link and shown != self.link:
                self.out.append(f" ({self.link})")
            self.link = None

    def handle_data(self, data: str) -> None:
        if not self.skip_tag and not self.stopped:
            self.out.append(data)


def _tidy(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("<", "\u2039").replace(">", "\u203a")
    text = "".join(
        ch if ch in "\n\t" or unicodedata.category(ch)[0] != "C" else " " for ch in text
    )
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return _BLANKS_RE.sub("\n\n", text).strip()


def _cut(text: str, max_chars: int) -> str:
    cut = text[:max_chars]
    nl = cut.rfind("\n")
    sp = cut.rfind(" ")
    edge = nl if nl >= max_chars // 2 else sp if sp >= max_chars // 2 else -1
    return (cut[:edge] if edge > 0 else cut).rstrip()


def html_to_text(html: str, max_chars: int) -> tuple[str, bool]:
    """(plain text, truncated). Never raises; unparseable input gives ''."""
    if not isinstance(html, str) or not html or max_chars <= 0:
        return "", False
    parser = _Extractor()
    too_long = len(html) > MAX_INPUT_CHARS
    try:
        parser.feed(html[:MAX_INPUT_CHARS])
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup is routine
        pass
    text = _tidy("".join(parser.out))
    if len(text) <= max_chars and not too_long:
        return text, False
    return (_cut(text, max_chars) + "\n" + TRUNCATED_MARKER).strip(), True
