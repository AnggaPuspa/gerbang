"""Markdown table fallback for Telegram HTML (no raw pipes or separators)."""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

from app.telegram_tables import convert_tables
from app.telegram_format import (
    markdown_to_telegram_html,
    prepare_html_chunks,
    render_ask_html,
    send_html_reply,
    split_telegram_html,
)

_RAW_SEP = re.compile(r"\|\s*:?-{1,}|-{3,}\s*\|")

T2 = "| Bab | Poin |\n|---|---|\n| Bab I | 15 |\n| Bab II | 20 |"
T3 = "| Bab | Kode | Poin |\n|:---|:--:|---:|\n| Bab I | A1, T01 | 15 |"
T4 = "| A | B | C | D |\n|--|--|--|--|\n| 1 | 2 | 3 | 4 |"


def conv(md: str) -> str:
    out = markdown_to_telegram_html(md)
    assert not _RAW_SEP.search(out), out
    return out


def test_two_columns():
    assert conv(T2).splitlines() == ["• <b>Bab I</b>: 15", "• <b>Bab II</b>: 20"]


def test_three_columns_with_alignment():
    assert conv(T3) == "• <b>Bab I</b> — Kode: A1, T01 · Poin: 15"


def test_four_columns():
    assert conv(T4) == "• <b>1</b> — B: 2 · C: 3 · D: 4"


def test_five_columns_and_no_outer_pipes():
    out = conv("a | b | c | d | e\n-|-|-|-|-\n1 | 2 | 3 | 4 | 5")
    assert out == "• <b>1</b> — b: 2 · c: 3 · d: 4 · e: 5"


def test_inline_formatting_in_cells():
    md = "| Item | Ket |\n|---|---|\n| **Tebal** | *miring* `a|b` [x](https://e.com) |"
    out = conv(md)
    assert out == (
        '• <b>Tebal</b>: <i>miring</i> <code>a|b</code> <a href="https://e.com">x</a>'
    )


def test_escaped_pipe_and_html_chars():
    out = conv("| K | V |\n|---|---|\n| a\\|b | <i>&</i> > 1 |")
    assert out == "• <b>a|b</b>: &lt;i&gt;&amp;&lt;/i&gt; &gt; 1"


def test_ragged_rows_and_empty_cells():
    md = "| A | B | C |\n|---|---|---|\n| x |\n| y | 1 | 2 | 3 |\n| | 5 | |"
    assert conv(md).splitlines() == [
        "• <b>x</b>",
        "• <b>y</b> — B: 1 · C: 2",
        "• B: 5",
    ]


def test_header_only_and_single_column():
    assert conv("| A | B |\n|---|---|") == "<b>A · B</b>"
    assert conv("| A |\n|---|\n| x |\n| y |").splitlines() == ["• x", "• y"]


def test_surrounding_text_gets_blank_lines():
    out = conv("Intro\n" + T2 + "\nPenutup\n\n- item")
    assert out == "Intro\n\n• <b>Bab I</b>: 15\n• <b>Bab II</b>: 20\n\nPenutup\n\n• item"


def test_fenced_code_table_untouched():
    out = markdown_to_telegram_html(f"```\n{T2}\n```")
    assert out == f"<pre>{T2}</pre>"


def test_inline_code_and_prose_pipes_untouched():
    assert markdown_to_telegram_html("`| a | b |`") == "<code>| a | b |</code>"
    for text in ("a | b", "cat x | grep y\n---", "| x |", "| x |\ntext | lain"):
        assert markdown_to_telegram_html(text) == text


def test_idempotent_on_converted_output():
    once = convert_tables(T3 + "\n\n" + T2)
    assert convert_tables(once) == once


def test_render_ask_html_converts_tables():
    out = render_ask_html(T2, ["courses"])
    assert "• <b>Bab I</b>: 15" in out and "|" not in out.split("<blockquote")[0]


def test_long_table_splits_without_broken_tags():
    rows = "\n".join(f"| **Bab {i}** | *deskripsi {i}* | {i} |" for i in range(400))
    html = conv("| Bab | Ket | Poin |\n|---|---|---|\n" + rows)
    chunks = split_telegram_html(html, 4096)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 4096
        for tag in ("b", "i"):
            assert chunk.count(f"<{tag}>") == chunk.count(f"</{tag}>")


def test_agent_path_sends_bullets_as_html():
    sent: list[tuple[str, dict]] = []

    async def send(text, **kwargs):
        sent.append((text, kwargs))

    async def run():
        for chunk in prepare_html_chunks("Rincian:\n\n" + T3):
            await send_html_reply(send, chunk)

    asyncio.run(run())
    text, kwargs = sent[0]
    assert kwargs["parse_mode"] == "HTML"
    assert "• <b>Bab I</b>" in text and "|" not in text
