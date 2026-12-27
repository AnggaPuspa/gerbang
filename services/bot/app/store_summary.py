"""DDL for the single-row session summary (names, paths, ids, decisions only)."""
from __future__ import annotations

SESSION_SUMMARY_DDL = """
CREATE TABLE IF NOT EXISTS session_summary (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    body       TEXT NOT NULL,
    folded_id  INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
)
"""
