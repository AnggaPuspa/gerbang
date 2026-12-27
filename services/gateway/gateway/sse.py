"""Incremental Server-Sent Events parsing. Untouched events are passed on byte-identical."""
from __future__ import annotations

import re

_EOL = re.compile(rb"\r\n|\r|\n")


class SSEParser:
    """Feed raw bytes, get back complete raw events (including their terminating blank line)."""

    def __init__(self, max_event_bytes: int = 4 * 1024 * 1024) -> None:
        self._buf = b""
        self._max = max_event_bytes

    def feed(self, chunk: bytes) -> list[bytes]:
        self._buf += chunk
        events: list[bytes] = []
        start = line_start = 0
        for m in _EOL.finditer(self._buf):
            if m.group() == b"\r" and m.end() == len(self._buf):
                break  # a trailing CR may still become CRLF
            if m.start() == line_start:  # empty line: the event is complete
                events.append(self._buf[start: m.end()])
                start = m.end()
            line_start = m.end()
        self._buf = self._buf[start:]
        if len(self._buf) > self._max:
            raise ValueError("SSE event too large")
        return events

    def rest(self) -> bytes:
        """Bytes of an unterminated trailing event."""
        data, self._buf = self._buf, b""
        return data


def event_data(raw: bytes) -> str | None:
    """Joined `data:` payload of one raw event, or None if it has none."""
    parts: list[str] = []
    for line in re.split(rb"\r\n|\r|\n", raw):
        if line.startswith(b"data:"):
            value = line[5:]
            parts.append((value[1:] if value.startswith(b" ") else value).decode("utf-8", "replace"))
    return "\n".join(parts) if parts else None


def replace_data(raw: bytes, payload: str) -> bytes:
    """Rebuild an event with a new single-line data payload, keeping its other fields."""
    kept = [ln for ln in re.split(rb"\r\n|\r|\n", raw) if ln and not ln.startswith(b"data:")]
    kept.append(b"data: " + payload.encode())
    return b"\n".join(kept) + b"\n\n"
