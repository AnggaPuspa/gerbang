"""Pure text helpers for capture: URL extraction, normalization, cleanup checks.

No Telegram, network or clock imports.
"""

from __future__ import annotations

import html
import re
import unicodedata

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:!?)]}>\"'»”’…"
_SENTENCE_RE = re.compile(r"[^.!?…\n]*[.!?…]+(?=\s|$)|[^.!?…\n]+$")
_ELLIPSIS = "…"


def _strip_trailing(url: str) -> str:
    while url and url[-1] in _TRAILING_PUNCT:
        # Keep a closing bracket that balances an opening one inside the URL.
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break
        url = url[:-1]
    return url


def _find_urls(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for m in _URL_RE.finditer(text):
        raw = _strip_trailing(m.group(0))
        if not raw:
            continue
        url = raw
        if url.lower().startswith("www."):
            url = "https://" + url
        # Reject a scheme or host with nothing after it.
        rest = re.sub(r"^(?:https?://|www\.)", "", raw, flags=re.IGNORECASE)
        if not rest or not re.search(r"[^\W_]", rest):
            continue
        found.append((m.start(), m.start() + len(raw), url))
    return found


def extract_urls(text: str) -> list[str]:
    """http(s) and www. URLs in order; trailing punctuation stripped."""
    return [u for _, _, u in _find_urls(text)]


def is_url_only(text: str) -> bool:
    """True when the text has at least one URL and nothing else but whitespace."""
    spans = _find_urls(text)
    if not spans:
        return False
    out: list[str] = []
    last = 0
    for start, end, _ in spans:
        out.append(text[last:start])
        last = end
    out.append(text[last:])
    return "".join(out).strip() == ""


def normalize_text(text: str) -> str:
    """NFC, drop control chars, collapse whitespace runs. Idempotent."""
    text = unicodedata.normalize("NFC", text)
    cleaned: list[str] = []
    for ch in text:
        if ch in "\n\r\u2028\u2029\x0b\x0c\x85":
            cleaned.append("\n")
        elif ch == "\t" or unicodedata.category(ch) == "Zs":
            cleaned.append(" ")
        elif unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            continue
        else:
            cleaned.append(ch)
    text = "".join(cleaned)
    lines = [re.sub(r" {2,}", " ", ln).strip() for ln in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # NFC of a joined string can differ from its parts; re-normalize to stay idempotent.
    return unicodedata.normalize("NFC", text).strip()


def excerpt(text: str, max_chars: int) -> str:
    """Prefix of the normalized text, at most max_chars, cut at a word boundary."""
    if max_chars <= 0:
        return ""
    norm = normalize_text(text)
    if len(norm) <= max_chars:
        return norm
    cut = norm[:max_chars]
    if norm[max_chars].isspace():
        return cut.rstrip()
    idx = max(cut.rfind(" "), cut.rfind("\n"))
    if idx > 0:
        return cut[:idx].rstrip()
    return cut


def one_line(value: str, max_chars: int) -> str:
    """Single line, normalized, at most max_chars (ellipsis marks a cut)."""
    flat = normalize_text(value).replace("\n", " ")
    flat = re.sub(r" {2,}", " ", flat).strip()
    if max_chars <= 0:
        return ""
    if len(flat) <= max_chars:
        return flat
    if max_chars == 1:
        return _ELLIPSIS
    return flat[: max_chars - 1].rstrip() + _ELLIPSIS


def accept_cleanup(raw: str, cleaned: str | None) -> str | None:
    """Return cleaned text if usable, else None (caller keeps the raw text)."""
    if cleaned is None:
        return None
    if not cleaned.strip():
        return None
    if len(cleaned) > 1.5 * len(raw) + 40:
        return None
    return cleaned


def limit_sentences(text: str, n: int) -> str:
    """First n sentences, in order."""
    if n <= 0:
        return ""
    text = text.strip()
    parts = [m.group(0).strip() for m in _SENTENCE_RE.finditer(text)]
    parts = [p for p in parts if p]
    if len(parts) <= n:
        return text
    return " ".join(parts[:n])


def limit_lines(text: str, n: int) -> str:
    """First n lines, in order."""
    if n <= 0:
        return ""
    lines = text.split("\n")
    if len(lines) <= n:
        return text
    return "\n".join(lines[:n])


def fit_confirmation(
    icon: str, label: str, preview: str, path: str, *, max_chars: int = 400
) -> str:
    """Up to 3 lines, HTML-escaped, within max_chars, always containing the path."""

    def esc(s: str) -> str:
        return html.escape(s, quote=False)

    head = esc(one_line(f"{icon} {label}".strip(), 80))
    path_line = esc(one_line(path, max(1, max_chars - 4)))
    if len(path_line) > max_chars:
        path_line = path_line[:max_chars]
    flat_preview = one_line(preview, 10_000)

    # Budget for head + preview + path with two newlines each.
    def build(prev_chars: int) -> str:
        lines = [head]
        if prev_chars > 0 and flat_preview:
            lines.append(esc(one_line(flat_preview, prev_chars)))
        lines.append(path_line)
        return "\n".join(lines)

    # Largest preview length that fits (length is monotonic in prev_chars).
    lo, hi = 0, min(len(flat_preview), max_chars)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(build(mid)) <= max_chars:
            lo = mid
        else:
            hi = mid - 1
    out = build(lo)
    if len(out) > max_chars:
        # Drop the label before the path.
        out = path_line
        if len(out) > max_chars:
            out = out[:max_chars]
    return out
