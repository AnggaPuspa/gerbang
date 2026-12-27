"""Markdown-to-Telegram-HTML rendering and safe HTML delivery.

Stdlib only (`html` + `re`) so the 150 MiB container stays lean.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Awaitable, Callable, Iterable

from telegram.error import BadRequest, TelegramError

from app.telegram_tables import convert_tables
from app.ui.copy import ASK_SOURCES_TITLE as SOURCES_TITLE

logger = logging.getLogger(__name__)

TELEGRAM_MAX_CHARS = 4096
RAW_CHUNK_CHARS = 3800
_PLACEHOLDER = "\x00{}\x00"
_SAFE_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_FENCE_RE = re.compile(r"```([^\n`]*)\r?\n(.*?)```", re.DOTALL)
_UNCLOSED_FENCE_RE = re.compile(r"```([^\n`]*)\r?\n(.*)$", re.DOTALL)
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$")
_BULLET_RE = re.compile(r"^(\s*)[-*]\s+")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_TAG_RE = re.compile(r"</?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?>")
_HTML_TAG_STRIP_RE = re.compile(r"</?[^>]+>")
_MD_MARK_RE = re.compile(r"(\*\*|__|~~|`)")
_SUMBER_LINE_RE = re.compile(
    r"(?im)^[ \t]*[*_~`]*[ \t]*sumber[ \t]*[*_~`]*[ \t]*:.*$"
)


def escape_html(text: str, *, quote: bool = False) -> str:
    """Escape ``&``, ``<``, ``>`` (and optionally quotes) for Telegram HTML."""
    return html.escape(text or "", quote=quote)


def strip_sumber_lines(text: str) -> str:
    """Remove model-written ``Sumber:`` lines so the bot can append its own."""
    cleaned = _SUMBER_LINE_RE.sub("", text or "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def format_source_footer(banks: Iterable[str]) -> str:
    """Italic Telegram HTML footer: ``Sumber: bank · bank``."""
    seen: list[str] = []
    for bank in banks:
        name = (bank or "").strip()
        if name and name not in seen:
            seen.append(name)
    if not seen:
        return ""
    joined = " · ".join(escape_html(name) for name in seen)
    return f"<i>Sumber: {joined}</i>"


def format_sources_quote(banks: Iterable[str]) -> str:
    """One expandable quote: a bold title line, then one bank per line.

    Bank names are HTML-escaped and de-duplicated. Returns "" when there are no banks.
    """
    seen: list[str] = []
    for bank in banks:
        name = (bank or "").strip()
        if name and name not in seen:
            seen.append(name)
    if not seen:
        return ""
    title = SOURCES_TITLE.format(n=len(seen))
    lines = "\n".join(escape_html(name) for name in seen)
    return f"<blockquote expandable><b>{title}</b>\n{lines}</blockquote>"


def telegram_html_to_plain(text: str) -> str:
    """Strip tags/markdown leftovers so a fallback reply stays readable."""
    plain = text or ""
    plain = re.sub(r"<br\s*/?>", "\n", plain, flags=re.IGNORECASE)
    plain = _HTML_TAG_STRIP_RE.sub("", plain)
    plain = html.unescape(plain)
    plain = _MD_MARK_RE.sub("", plain)
    plain = re.sub(r"[ \t]+\n", "\n", plain)
    return plain.strip()


def markdown_to_telegram_html(text: str) -> str:
    """Convert common LLM Markdown into Telegram Bot API HTML."""
    if not text:
        return ""

    stash: list[str] = []

    def hold(fragment: str) -> str:
        stash.append(fragment)
        return _PLACEHOLDER.format(len(stash) - 1)

    body = text.replace("\r\n", "\n")

    def _fence(match: re.Match[str]) -> str:
        code = match.group(2)
        if code.endswith("\n"):
            code = code[:-1]
        return hold(f"<pre>{escape_html(code)}</pre>")

    body = _FENCE_RE.sub(_fence, body)
    body = _UNCLOSED_FENCE_RE.sub(lambda m: m.group(2), body)

    body = _extract_inline_code(body, hold)
    # Drop leftover / unbalanced backticks so they never leak to Telegram.
    body = body.replace("`", "")

    body = convert_tables(body)
    body = _convert_blockquotes(body, hold)
    body = escape_html(body)
    body = _convert_links(body)
    body = _convert_blocks(body)
    body = _BOLD_RE.sub(r"<b>\1</b>", body)
    body = _STRIKE_RE.sub(r"<s>\1</s>", body)
    body = _ITALIC_RE.sub(r"<i>\1</i>", body)

    for index, fragment in enumerate(stash):
        body = body.replace(escape_html(_PLACEHOLDER.format(index)), fragment)
        body = body.replace(_PLACEHOLDER.format(index), fragment)
    return body


def split_markdown_chunks(text: str, limit: int = RAW_CHUNK_CHARS) -> list[str]:
    """Split raw Markdown on paragraph/newline boundaries before conversion."""
    body = text or ""
    if len(body) <= limit:
        return [body]
    chunks: list[str] = []
    remaining = body
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        window = remaining[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        piece = remaining[:cut].rstrip()
        if not piece:
            piece = remaining[:limit]
            cut = limit
        chunks.append(piece)
        remaining = remaining[cut:].lstrip()
    return chunks or [body]


def split_telegram_html(text: str, limit: int = TELEGRAM_MAX_CHARS) -> list[str]:
    """Split Telegram HTML without leaving unclosed tags in any chunk."""
    body = text or ""
    if len(body) <= limit:
        return [body] if body else [""]

    chunks: list[str] = []
    remaining = body
    reopen: list[tuple[str, str]] = []

    while remaining:
        prefix = "".join(open_tag for _, open_tag in reopen)
        budget = max(limit - len(prefix) - 32, limit // 2)
        candidate = prefix + remaining
        if len(candidate) <= limit:
            chunks.append(candidate)
            break

        cut = _best_html_cut(remaining, budget)
        head = remaining[:cut]
        tail = remaining[cut:]
        stack = list(reopen)
        _walk_tags(head, stack)
        closing = "".join(f"</{name}>" for name, _ in reversed(stack))
        chunk = prefix + head.rstrip() + closing
        if len(chunk) > limit:
            # Closing tags overflowed; shrink the cut and retry once.
            overflow = len(chunk) - limit
            cut = max(1, cut - overflow)
            head = remaining[:cut]
            tail = remaining[cut:]
            stack = list(reopen)
            _walk_tags(head, stack)
            closing = "".join(f"</{name}>" for name, _ in reversed(stack))
            chunk = (prefix + head.rstrip() + closing)[:limit]
        chunks.append(chunk)
        reopen = stack
        remaining = tail.lstrip()
        if not remaining and reopen:
            # Safety: never emit a trailing reopen-only chunk.
            break
    return chunks or [body[:limit]]


def prepare_html_chunks(
    markdown: str,
    *,
    footer_html: str | None = None,
    raw_limit: int = RAW_CHUNK_CHARS,
    html_limit: int = TELEGRAM_MAX_CHARS,
) -> list[str]:
    """Split Markdown first, convert each chunk, then keep HTML under the limit."""
    md_chunks = split_markdown_chunks(markdown or "", raw_limit)
    html_chunks = [markdown_to_telegram_html(part) for part in md_chunks]
    if footer_html:
        if html_chunks:
            html_chunks[-1] = (
                f"{html_chunks[-1]}\n\n{footer_html}" if html_chunks[-1] else footer_html
            )
        else:
            html_chunks = [footer_html]

    out: list[str] = []
    for chunk in html_chunks:
        if len(chunk) <= html_limit:
            out.append(chunk)
        else:
            out.extend(split_telegram_html(chunk, html_limit))
    return out or [""]


def render_ask_html(answer: str, banks: Iterable[str]) -> str:
    """Render a grounded ``/ask`` answer plus the expandable sources quote."""
    body = strip_sumber_lines(answer)
    html_body = markdown_to_telegram_html(body)
    quote = format_sources_quote(banks)
    if html_body and quote:
        return f"{html_body}\n\n{quote}"
    return html_body or quote


async def send_html_reply(
    send: Callable[..., Awaitable[Any]],
    html_text: str,
    **send_kwargs: Any,
) -> Any:
    """Send one HTML chunk; fall back to plain text on Telegram parse errors."""
    try:
        return await send(
            html_text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            **send_kwargs,
        )
    except (BadRequest, TelegramError) as exc:
        if not _is_parse_or_bad_request(exc):
            raise
        logger.warning("Telegram rejected HTML (%s); sending plain text", exc)
        plain = telegram_html_to_plain(html_text) or html_text
        return await send(plain, disable_web_page_preview=True, **send_kwargs)


async def reply_llm_markdown(
    message: Any,
    markdown: str,
    *,
    footer_html: str | None = None,
) -> None:
    """Convert LLM Markdown and reply in HTML, splitting long answers."""
    chunks = prepare_html_chunks(markdown, footer_html=footer_html)
    for chunk in chunks:
        if not chunk:
            continue
        try:
            await send_html_reply(message.reply_text, chunk)
        except Exception:
            logger.exception("failed to send LLM reply")
            break


def _looks_like_inline_code(content: str) -> bool:
    """Reject spans created by stray LLM backticks such as `` `repo/name) ``."""
    if not content or "\n" in content:
        return False
    close = content.find(")")
    opened = content.find("(")
    if close != -1 and (opened == -1 or close < opened):
        return False
    if ")," in content:
        return False
    return True


def _extract_inline_code(text: str, hold: Callable[[str], str]) -> str:
    """Pair inline backticks, skipping malformed / unbalanced spans."""
    out: list[str] = []
    i = 0
    while i < len(text):
        start = text.find("`", i)
        if start == -1:
            out.append(text[i:])
            break
        out.append(text[i:start])
        end = text.find("`", start + 1)
        if end == -1 or "\n" in text[start + 1 : end]:
            # Unmatched opener: drop the backtick and keep scanning.
            i = start + 1
            continue
        content = text[start + 1 : end]
        if _looks_like_inline_code(content):
            out.append(hold(f"<code>{escape_html(content)}</code>"))
            i = end + 1
        else:
            i = start + 1
    return "".join(out)


def _convert_blockquotes(text: str, hold: Callable[[str], str]) -> str:
    lines = text.split("\n")
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        inner = "\n".join(buf)
        tag = "blockquote expandable" if len(buf) >= 4 or len(inner) > 280 else "blockquote"
        # Inner Markdown is converted after the quote is stashed, so convert now
        # on the raw quote body (already free of outer fences/code).
        rendered = markdown_to_telegram_html(inner)
        out.append(hold(f"<{tag}>{rendered}</blockquote>"))
        buf.clear()

    for line in lines:
        match = _QUOTE_RE.match(line)
        if match:
            buf.append(match.group(1))
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


def _convert_links(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        raw_url = html.unescape(url)
        if not _SAFE_URL_RE.match(raw_url):
            return match.group(0)
        href = escape_html(raw_url, quote=True)
        return f'<a href="{href}">{label}</a>'

    return _LINK_RE.sub(repl, text)


def _convert_blocks(text: str) -> str:
    lines: list[str] = []
    for line in text.split("\n"):
        heading = _HEADING_RE.match(line)
        if heading:
            lines.append(f"<b>{heading.group(1).strip()}</b>")
            continue
        bullet = _BULLET_RE.match(line)
        if bullet:
            indent = bullet.group(1).replace("\t", "  ")
            level = 1 if len(indent) >= 2 else 0
            prefix = "  • " if level else "• "
            lines.append(prefix + line[bullet.end() :])
            continue
        lines.append(line)
    return "\n".join(lines)


def _best_html_cut(text: str, limit: int) -> int:
    window = text[:limit]
    for sep in ("\n\n", "\n", " "):
        cut = window.rfind(sep)
        if cut >= limit // 2 and not _inside_tag(text, cut):
            return cut
    cut = limit
    while cut > 0 and _inside_tag(text, cut):
        cut -= 1
    return max(cut, 1)


def _inside_tag(text: str, index: int) -> bool:
    last_open = text.rfind("<", 0, index)
    last_close = text.rfind(">", 0, index)
    return last_open > last_close


def _walk_tags(fragment: str, stack: list[tuple[str, str]]) -> None:
    for match in _TAG_RE.finditer(fragment):
        raw = match.group(0)
        name = match.group(1).lower()
        if raw.startswith("</"):
            for i in range(len(stack) - 1, -1, -1):
                if stack[i][0] == name:
                    del stack[i:]
                    break
        elif not raw.endswith("/>"):
            stack.append((name, raw))


def _is_parse_or_bad_request(exc: Exception) -> bool:
    if isinstance(exc, BadRequest):
        return True
    message = str(exc).lower()
    return "can't parse" in message or "parse entities" in message
