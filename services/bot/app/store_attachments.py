"""SQLite rows for the per-chat session attachment list.

Metadata only: name, kind, size, time, file reference, saved status and Drive paths. The
``caption`` and ``snippet`` columns are kept for schema compatibility but always written
empty, so document or image text never rests in the database.
"""
from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger(__name__)

SESSION_ATTACHMENT_DDL = """
CREATE TABLE IF NOT EXISTS session_attachment (
    chat_id        TEXT NOT NULL,
    idx            INTEGER NOT NULL,
    file_id        TEXT NOT NULL,
    file_unique_id TEXT NOT NULL DEFAULT '',
    kind           TEXT NOT NULL,
    mime           TEXT NOT NULL DEFAULT '',
    name           TEXT NOT NULL DEFAULT '',
    size           INTEGER NOT NULL DEFAULT 0,
    caption        TEXT NOT NULL DEFAULT '',
    snippet        TEXT NOT NULL DEFAULT '',
    sent_at        REAL NOT NULL,
    uploads        TEXT NOT NULL DEFAULT '{}',
    routing_checked INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_session_attachment_sent ON session_attachment (sent_at)
"""

_COLS = (
    "chat_id, idx, file_id, file_unique_id, kind, mime, name, size, caption, snippet,"
    " sent_at, uploads, routing_checked"
)


class AttachmentRows:
    """Thin accessor over a Store. Every method is safe to call from any thread."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def save(self, chat_id: object, item: Any, sent_at: float) -> None:
        row = (
            str(chat_id), int(item.index), item.file_id, item.file_unique_id, item.kind,
            item.mime, item.name, int(item.size), "", "", float(sent_at),
            json.dumps(item.uploads, ensure_ascii=False), 1 if item.routing_checked else 0,
        )
        with self._store.transaction() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO session_attachment ({_COLS}) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                row,
            )

    def load(self, chat_id: object, min_sent_at: float) -> list[dict]:
        """Rows of the chat sent at or after ``min_sent_at``, oldest first."""
        with self._store._lock:
            rows = self._store._conn.execute(
                f"SELECT {_COLS} FROM session_attachment WHERE chat_id = ? AND sent_at >= ? "
                "ORDER BY idx",
                (str(chat_id), float(min_sent_at)),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["uploads"] = {str(k): str(v) for k, v in json.loads(d["uploads"]).items()}
            except (ValueError, AttributeError):
                d["uploads"] = {}
            out.append(d)
        return out

    def delete_chat(self, chat_id: object, up_to: float | None = None) -> None:
        """Delete a chat's rows; with ``up_to`` only rows sent at or before that time."""
        with self._store.transaction() as conn:
            if up_to is None:
                conn.execute("DELETE FROM session_attachment WHERE chat_id = ?", (str(chat_id),))
            else:
                conn.execute(
                    "DELETE FROM session_attachment WHERE chat_id = ? AND sent_at <= ?",
                    (str(chat_id), float(up_to)),
                )

    def delete_index(self, chat_id: object, idx: int) -> None:
        with self._store.transaction() as conn:
            conn.execute(
                "DELETE FROM session_attachment WHERE chat_id = ? AND idx = ?",
                (str(chat_id), int(idx)),
            )

    def purge_before(self, min_sent_at: float) -> None:
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM session_attachment WHERE sent_at < ?", (float(min_sent_at),))
