"""Fallback: turn GFM Markdown tables into bullet lines (Telegram has no tables).

Runs on raw Markdown before inline conversion, after code blocks and inline code
are stashed, so cells keep their bold/italic/link formatting and code is untouched.
"""

from __future__ import annotations

import re

_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_PIPE_SPLIT_RE = re.compile(r"(?<!\\)\|")
_BOLD_MARK_RE = re.compile(r"\*\*|__")
_JOINER = " · "


def _split_row(line: str) -> list[str]:
    row = line.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [cell.strip().replace("\\|", "|") for cell in _PIPE_SPLIT_RE.split(row)]


def _is_separator(line: str, columns: int) -> bool:
    if "|" not in line or "-" not in line:
        return False
    cells = _split_row(line)
    return len(cells) == columns and all(_SEP_CELL_RE.match(c) for c in cells)


def _plain(cell: str) -> str:
    """Cell text safe to wrap in ``**...**`` (no nested bold markers)."""
    return _BOLD_MARK_RE.sub("", cell).strip()


def _fit(cells: list[str], columns: int) -> list[str]:
    return (cells + [""] * columns)[:columns]


def _render_row(headers: list[str], cells: list[str]) -> str:
    label, rest = cells[0], cells[1:]
    if len(cells) == 1:
        return f"- {label}" if label else ""
    if len(cells) == 2:
        value = rest[0]
        if label and value:
            return f"- **{_plain(label)}**: {value}"
        if label:
            return f"- **{_plain(label)}**"
        return f"- {value}" if value else ""
    pairs = [f"{h}: {v}" if h else v for h, v in zip(headers[1:], rest) if v]
    body = _JOINER.join(pairs)
    if label and body:
        return f"- **{_plain(label)}** — {body}"
    if label:
        return f"- **{_plain(label)}**"
    return f"- {body}" if body else ""


def _render_table(header: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        title = _JOINER.join(_plain(h) for h in header if _plain(h))
        return [f"**{title}**"] if title else []
    headers = [_plain(h) for h in header]
    rendered = [_render_row(headers, row) for row in rows]
    return [line for line in rendered if line]


def convert_tables(text: str) -> str:
    """Replace GFM tables with bullet lines; other text is returned unchanged."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if "|" in line and i + 1 < len(lines):
            header = _split_row(line)
            if _is_separator(lines[i + 1], len(header)):
                j = i + 2
                rows: list[list[str]] = []
                while j < len(lines) and lines[j].strip() and "|" in lines[j]:
                    rows.append(_fit(_split_row(lines[j]), len(header)))
                    j += 1
                if out and out[-1].strip():
                    out.append("")
                out.extend(_render_table(header, rows))
                if j < len(lines) and lines[j].strip():
                    out.append("")
                i = j
                continue
        out.append(line)
        i += 1
    return "\n".join(out)
