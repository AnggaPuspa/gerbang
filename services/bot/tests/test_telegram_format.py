"""Unit tests for Telegram HTML rendering and safe delivery."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from telegram.error import BadRequest

from app.telegram_format import (
    format_source_footer,
    markdown_to_telegram_html,
    prepare_html_chunks,
    render_ask_html,
    reply_llm_markdown,
    send_html_reply,
    split_markdown_chunks,
    split_telegram_html,
    strip_sumber_lines,
    telegram_html_to_plain,
)


def test_escapes_html_in_prose_and_code():
    prose = markdown_to_telegram_html("pakai A & B < C > D")
    assert prose == "pakai A &amp; B &lt; C &gt; D"

    code = markdown_to_telegram_html("nilai `a < b && c > d` ya")
    assert "<code>a &lt; b &amp;&amp; c &gt; d</code>" in code
    assert "<code>a < b" not in code

    fence = markdown_to_telegram_html("```python\nif a < b & c:\n    pass\n```")
    assert fence == "<pre>if a &lt; b &amp; c:\n    pass</pre>"
    assert "<b>" not in fence


def test_converts_bold_italic_strike_heading_and_links():
    html = markdown_to_telegram_html(
        "# Judul\n**tebal** dan *miring* serta ~~coret~~\n"
        "lihat [docs](https://example.com/a?x=1&y=2) dan [nope](javascript:alert(1))"
    )
    assert "<b>Judul</b>" in html
    assert "<b>tebal</b>" in html
    assert "<i>miring</i>" in html
    assert "<s>coret</s>" in html
    assert '<a href="https://example.com/a?x=1&amp;y=2">docs</a>' in html
    assert "javascript:" in html
    assert "<a href=\"javascript:" not in html


def test_converts_bullets_and_keeps_two_levels():
    html = markdown_to_telegram_html("- satu\n- dua\n  - nested\n* tiga")
    assert html.splitlines() == ["• satu", "• dua", "  • nested", "• tiga"]


def test_fenced_code_does_not_mangle_inner_markdown():
    html = markdown_to_telegram_html("```\n**jangan tebal** dan `x`\n```")
    assert html == "<pre>**jangan tebal** dan `x`</pre>"


def test_inline_code_and_stray_backticks():
    html = markdown_to_telegram_html("repo `example-org/project-x` siap")
    assert html == "repo <code>example-org/project-x</code> siap"

    leaked = markdown_to_telegram_html(
        "CBT Gamma (repo `example-org/project-x), App Alpha (repo `example-org/project-x)"
    )
    assert "`" not in leaked
    assert "<code>" not in leaked
    assert "example-org/project-x" in leaked
    assert "example-org/project-x" in leaked


def test_blockquote_and_expandable():
    short = markdown_to_telegram_html("> kutipan **penting**")
    assert short.startswith("<blockquote>")
    assert "<b>penting</b>" in short

    long = markdown_to_telegram_html("> a\n> b\n> c\n> d")
    assert long.startswith("<blockquote expandable>")
    assert long.endswith("</blockquote>")


def test_observed_ask_markdown_becomes_clean_html():
    raw = (
        "Kamu **Budi Santoso** - mahasiswa Example University (Springfield) "
        "yang juga mengelola beberapa proyek pribadi: CBT Gamma (repo "
        "`example-org/project-x), App Alpha (repo `example-org/project-x), dan "
        "gerbang-bot (repo `example-org/project-x). Kamu juga "
        "terlibat dalam proyek Drive Hindsight Bridge (arsitektur & deploy di VPS).\n\n"
        "Sumber: [personal]. [courses] [drive-hindsight-bridge]"
    )
    html = render_ask_html(raw, ["personal", "courses", "drive-hindsight-bridge"])
    assert "**" not in html
    assert "`" not in html
    assert "<b>Budi Santoso</b>" in html
    assert "<code>" not in html
    assert "&amp;" in html
    assert html.endswith(
        "<blockquote expandable><b>Sumber · 3 bank</b>\n"
        "personal\ncourses\ndrive-hindsight-bridge</blockquote>"
    )
    assert "[personal]" not in html


def test_source_footer_dedupes_and_strips_model_sumber():
    assert strip_sumber_lines("Halo\n\nSumber: [personal]. [x]") == "Halo"
    footer = format_source_footer(["personal", "personal", "courses", ""])
    assert footer == "<i>Sumber: personal · courses</i>"
    html = render_ask_html(
        "Jawaban.\n\n**Sumber:** personal",
        ["personal", "courses"],
    )
    assert html.lower().count("sumber:") == 0  # the model's line is stripped
    assert html.count("<blockquote expandable>") == 1
    assert html.endswith(
        "<blockquote expandable><b>Sumber · 2 bank</b>\npersonal\ncourses</blockquote>"
    )


def test_split_markdown_then_html_without_broken_tags():
    paragraph = "Ini **penting** dan `kode`.\n\n"
    markdown = paragraph * 250
    chunks = prepare_html_chunks(markdown, footer_html="<i>Sumber: personal</i>")
    assert len(chunks) > 1
    assert all(len(c) <= 4096 for c in chunks)
    assert chunks[-1].endswith("<i>Sumber: personal</i>")
    for chunk in chunks:
        assert chunk.count("<b>") == chunk.count("</b>")
        assert chunk.count("<code>") == chunk.count("</code>")
        assert chunk.count("<i>") == chunk.count("</i>")
        assert "`" not in chunk
        assert "**" not in chunk


def test_split_telegram_html_closes_and_reopens_tags():
    html = "<b>" + ("kata " * 900) + "akhir</b>"
    chunks = split_telegram_html(html, limit=200)
    assert len(chunks) > 1
    assert all(len(c) <= 200 for c in chunks)
    assert chunks[0].startswith("<b>") and chunks[0].endswith("</b>")
    assert chunks[1].startswith("<b>")
    assert chunks[-1].endswith("</b>")


def test_split_markdown_chunks_prefers_paragraphs():
    text = ("alpha\n\n" * 20) + ("beta " * 40)
    chunks = split_markdown_chunks(text, limit=40)
    assert all(len(c) <= 40 for c in chunks)
    assert "".join(chunks).replace("\n", "").replace(" ", "") == text.replace(
        "\n", ""
    ).replace(" ", "")


def test_plain_fallback_strips_tags_and_markdown():
    plain = telegram_html_to_plain("<b>Budi</b> &amp; <code>repo</code> **x** `y`")
    assert plain == "Budi & repo x y"


def test_send_html_reply_falls_back_on_bad_request():
    calls: list[tuple[str, dict]] = []

    async def send(text, **kwargs):
        calls.append((text, kwargs))
        if kwargs.get("parse_mode") == "HTML":
            raise BadRequest("Can't parse entities: can't find end tag")
        return SimpleNamespace(message_id=1)

    asyncio.run(send_html_reply(send, "<b>Halo</b>"))
    assert calls[0][1]["parse_mode"] == "HTML"
    assert calls[0][1]["disable_web_page_preview"] is True
    assert calls[1][0] == "Halo"
    assert "parse_mode" not in calls[1][1]


def test_reply_llm_markdown_sends_html_chunks():
    message = SimpleNamespace(calls=[])

    async def reply_text(text, **kwargs):
        message.calls.append((text, kwargs))

    message.reply_text = reply_text
    asyncio.run(reply_llm_markdown(message, "Jawaban **tebal**."))
    assert message.calls[0][0] == "Jawaban <b>tebal</b>."
    assert message.calls[0][1]["parse_mode"] == "HTML"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("**x**", "<b>x</b>"),
        ("*x*", "<i>x</i>"),
        ("~~x~~", "<s>x</s>"),
    ],
)
def test_basic_inline_markup(raw, expected):
    assert markdown_to_telegram_html(raw) == expected
