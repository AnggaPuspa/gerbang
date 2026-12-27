"""Property tests for app.capture.cleaning."""

from __future__ import annotations

import html
import re

from hypothesis import given, strategies as st

from app.capture.cleaning import (
    accept_cleanup,
    excerpt,
    extract_urls,
    fit_confirmation,
    is_url_only,
    limit_lines,
    limit_sentences,
    normalize_text,
    one_line,
)
from app.capture.links import MIN_TEXT_CHARS, PageContent, fetch_status, parse_html

_ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"
_label = st.text(alphabet=_ALNUM, min_size=1, max_size=8)
_host = st.builds(
    lambda labels, tld: ".".join(labels + [tld]),
    st.lists(_label, min_size=1, max_size=2),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=4),
)
_path = st.one_of(
    st.just(""),
    st.builds(
        lambda segs: "/" + "/".join(segs),
        st.lists(st.text(alphabet=_ALNUM + "-_", min_size=1, max_size=6), max_size=3),
    ),
)
_prefix = st.sampled_from(["http://", "https://", "www."])
_url = st.builds(lambda p, h, path: (p, h + path), _prefix, _host, _path)
_word = st.text(alphabet="abcdefghij", min_size=1, max_size=6)
_ws = st.sampled_from([" ", "  ", "\n", "\t", "\r\n"])


def _expected(prefix: str, rest: str) -> str:
    return ("https://www." if prefix == "www." else prefix) + rest


# Feature: daily-capture-routines-natural-ask, Property 6: URL extraction and URL-only detection
@given(st.text(max_size=200))
def test_extract_urls_shape_on_arbitrary_text(text: str) -> None:
    """**Validates: Requirements 4.1, 4.4, 20.3**"""
    urls = extract_urls(text)
    pos = 0
    lowered = text.lower()
    for url in urls:
        assert url.lower().startswith(("http://", "https://"))
        assert url[-1] not in ".,;:!?"
        body = url.lower()
        candidates = [body]
        if body.startswith("https://www."):
            candidates.append(body[len("https://"):])
        hits = [lowered.find(c, pos) for c in candidates]
        hits = [h for h in hits if h >= 0]
        assert hits, "URL not found in order in the text"
        pos = min(hits) + 1
    if is_url_only(text):
        assert urls


# Feature: daily-capture-routines-natural-ask, Property 6: URL extraction and URL-only detection
@given(
    st.lists(_url, min_size=1, max_size=4),
    st.lists(_ws, min_size=3, max_size=3),
    st.sampled_from(["", ".", ",", "!", "?", ";", ":"]),
)
def test_url_only_text_extracts_all_urls_in_order(urls, seps, punct) -> None:
    """**Validates: Requirements 4.1, 4.4, 20.3**"""
    expected = [_expected(p, r) for p, r in urls]
    raw = [p + r for p, r in urls]
    text = seps[0].join(raw) + punct
    assert extract_urls(text) == expected
    # Stripped trailing punctuation stays in the text, so it is not URL-only.
    assert is_url_only(seps[1] + seps[0].join(raw) + seps[2])
    assert is_url_only(text) == (punct == "")


# Feature: daily-capture-routines-natural-ask, Property 6: URL extraction and URL-only detection
@given(st.lists(_word, min_size=1, max_size=4), _url, _word, st.booleans())
def test_url_with_other_words_is_not_url_only(words, url, extra, before) -> None:
    """**Validates: Requirements 4.1, 4.4, 20.3**"""
    p, r = url
    link = p + r
    text = f"{extra} {link}" if before else f"{link} {extra}"
    assert extract_urls(text) == [_expected(p, r)]
    assert not is_url_only(text)
    sentence = " ".join(words)
    assert extract_urls(sentence) == []
    assert not is_url_only(sentence)
    assert not is_url_only("")
    assert not is_url_only("  \n ")


_sentence = st.builds(
    lambda words, end: " ".join(words) + end,
    st.lists(_word, min_size=1, max_size=5),
    st.sampled_from([".", "!", "?"]),
)
_path_text = st.text(alphabet=_ALNUM + "/_-.&<>", min_size=1, max_size=60)


# Feature: daily-capture-routines-natural-ask, Property 10: Rendered outputs stay within their bounds
@given(st.text(max_size=300), st.integers(min_value=0, max_value=200))
def test_excerpt_and_one_line_within_bounds(text: str, n: int) -> None:
    """**Validates: Requirements 3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2**"""
    ex = excerpt(text, n)
    assert len(ex) <= n
    assert normalize_text(text).startswith(ex)
    line = one_line(text, n)
    assert len(line) <= n
    assert "\n" not in line


# Feature: daily-capture-routines-natural-ask, Property 10: Rendered outputs stay within their bounds
@given(
    st.lists(_sentence, min_size=0, max_size=8),
    st.integers(min_value=0, max_value=5),
)
def test_limit_sentences_bounded_and_ordered(sentences, n) -> None:
    """**Validates: Requirements 3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2**"""
    text = " ".join(sentences)
    out = limit_sentences(text, n)
    assert out == " ".join(sentences[:n])


# Feature: daily-capture-routines-natural-ask, Property 10: Rendered outputs stay within their bounds
@given(st.text(max_size=200), st.integers(min_value=0, max_value=6))
def test_limit_lines_bounded_and_ordered(text: str, n: int) -> None:
    """**Validates: Requirements 3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2**"""
    out = limit_lines(text, n)
    assert (len(out.split("\n")) if out else 0) <= n
    assert text.startswith(out)


# Feature: daily-capture-routines-natural-ask, Property 10: Rendered outputs stay within their bounds
@given(st.text(max_size=300), st.text(max_size=300), _path_text)
def test_fit_confirmation_bounded_and_keeps_path(label, preview, path) -> None:
    """**Validates: Requirements 3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2**"""
    out = fit_confirmation("📝", label, preview, path)
    assert len(out) <= 400
    assert len(out.split("\n")) <= 3
    assert html.escape(path, quote=False) in out
    assert re.search(r"<(?!/?\w)", out) is None or "&lt;" in out


# Feature: daily-capture-routines-natural-ask, Property 11: Transcript cleanup falls back to the raw text
@given(st.text(max_size=300), st.one_of(st.none(), st.text(max_size=600)))
def test_accept_cleanup_falls_back_to_raw(raw: str, cleaned) -> None:
    """**Validates: Requirements 3.3, 3.4**"""
    result = accept_cleanup(raw, cleaned)
    usable = (
        cleaned is not None
        and bool(cleaned.strip())
        and len(cleaned) <= 1.5 * len(raw) + 40
    )
    if usable:
        assert result == cleaned
    else:
        assert result is None


# ---------------------------------------------------------------- Property 9
_hword = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=10)
_htext = st.builds(
    lambda words, sep: sep.join(words),
    st.lists(_hword, min_size=1, max_size=40),
    st.sampled_from([" ", "  ", "\n", " \t "]),
)
_hidden = st.builds(
    lambda tag, body: f"<{tag}>SECRETHIDDEN {body}</{tag}>",
    st.sampled_from(["script", "style", "noscript"]),
    _hword,
)
_inline = st.builds(
    lambda tag, body: f"<{tag}>{body}</{tag}>",
    st.sampled_from(["p", "div", "b", "span", "li", "h2", "article", "main"]),
    _htext,
)
_entity = st.just("&lt;b> &amp; &quot;")
_fragment = st.one_of(_htext, _inline, _hidden, _entity)


@st.composite
def st_html(draw):
    """HTML document with visible text, hidden blocks, entities, optional title/meta."""
    parts = draw(st.lists(_fragment, max_size=12))
    head = ""
    if draw(st.booleans()):
        head += f"<title>{draw(_htext)}</title>"
    if draw(st.booleans()):
        head += f'<meta name="description" content="{draw(_hword)} {draw(_hword)}">'
    has_entity = any(p.startswith("&lt;") for p in parts)
    doc = f"<html><head>{head}</head><body>{''.join(parts)}</body></html>"
    return doc, has_entity


# Feature: daily-capture-routines-natural-ask, Property 9: HTML extraction is clean, and the fetch status follows the text length
@given(st_html(), st.integers(min_value=0, max_value=1000))
def test_parse_html_is_clean_and_status_follows_length(doc_and_flag, max_chars) -> None:
    """**Validates: Requirements 4.2, 4.12**"""
    doc, has_entity = doc_and_flag
    page = parse_html(doc.encode("utf-8"), "text/html; charset=utf-8", max_chars)

    assert "SECRETHIDDEN" not in page.text
    assert len(page.text) <= max_chars
    if not has_entity:  # an entity such as &lt;b> legitimately decodes to literal text
        assert "<" not in page.text and ">" not in page.text
    assert "  " not in page.text
    assert "\n\n\n" not in page.text
    assert normalize_text(page.text) == page.text
    for line in page.text.split("\n"):
        assert line == line.strip()
    for value in (page.title, page.description):
        assert "\n" not in value and "\r" not in value
        assert value == value.strip()
    assert normalize_text(normalize_text(doc)) == normalize_text(doc)

    expected = (
        "ok"
        if len(page.text) >= MIN_TEXT_CHARS
        else "partial"
        if page.title or page.description
        else "failed"
    )
    assert fetch_status(page) == expected


# Feature: daily-capture-routines-natural-ask, Property 9: HTML extraction is clean, and the fetch status follows the text length
@given(st.integers(min_value=0, max_value=400), st.text(max_size=20), st.text(max_size=20))
def test_fetch_status_thresholds(n: int, title: str, description: str) -> None:
    """**Validates: Requirements 4.2, 4.12**"""
    page = PageContent(title=title, description=description, text="x" * n, looks_js_only=False)
    if n >= MIN_TEXT_CHARS:
        assert fetch_status(page) == "ok"
    elif title or description:
        assert fetch_status(page) == "partial"
    else:
        assert fetch_status(page) == "failed"
