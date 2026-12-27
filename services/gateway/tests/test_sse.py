from __future__ import annotations

from gateway.sse import SSEParser, event_data, replace_data


def test_parser_handles_all_line_endings_and_splits() -> None:
    raw = b"id: 1\r\ndata: a\r\n\r\ndata: b\ndata: c\n\ndata: d\r\rdata: e\n\n"
    for size in (1, 2, 3, 7, len(raw)):
        parser = SSEParser()
        events: list[bytes] = []
        for i in range(0, len(raw), size):
            events += parser.feed(raw[i:i + size])
        assert events == [b"id: 1\r\ndata: a\r\n\r\n", b"data: b\ndata: c\n\n", b"data: d\r\r", b"data: e\n\n"]
        assert parser.rest() == b""


def test_unterminated_tail_and_data_helpers() -> None:
    parser = SSEParser()
    assert parser.feed(b"data: x\n") == []
    assert parser.rest() == b"data: x\n"
    assert event_data(b"event: m\ndata: a\ndata: b\n\n") == "a\nb"
    assert event_data(b": ping\n\n") is None
    assert replace_data(b"id: 3\nevent: m\ndata: old\n\n", "new") == b"id: 3\nevent: m\ndata: new\n\n"
