"""SQLite storage (WAL) with versioned migrations."""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

MIGRATIONS: list[str] = [
    """
    CREATE TABLE clients (
        client_id TEXT PRIMARY KEY,
        secret_hash TEXT,
        client_name TEXT NOT NULL,
        redirect_uris TEXT NOT NULL,
        grant_types TEXT NOT NULL,
        auth_method TEXT NOT NULL,
        created_at REAL NOT NULL,
        token_issued INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE auth_codes (
        code_hash TEXT PRIMARY KEY,
        client_id TEXT NOT NULL,
        redirect_uri TEXT NOT NULL,
        code_challenge TEXT NOT NULL,
        resource TEXT NOT NULL,
        scope TEXT NOT NULL,
        family_id TEXT NOT NULL,
        expires_at REAL NOT NULL,
        used INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE access_tokens (
        token_hash TEXT PRIMARY KEY,
        client_id TEXT NOT NULL,
        resource TEXT NOT NULL,
        scope TEXT NOT NULL,
        family_id TEXT NOT NULL,
        expires_at REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_access_family ON access_tokens(family_id);
    CREATE TABLE refresh_tokens (
        token_hash TEXT PRIMARY KEY,
        family_id TEXT NOT NULL,
        client_id TEXT NOT NULL,
        resource TEXT NOT NULL,
        scope TEXT NOT NULL,
        expires_at REAL NOT NULL,
        used_at REAL,
        revoked INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_refresh_family ON refresh_tokens(family_id);
    CREATE TABLE sessions (
        sid TEXT PRIMARY KEY,
        csrf TEXT NOT NULL,
        authed INTEGER NOT NULL DEFAULT 0,
        expires_at REAL NOT NULL
    );
    CREATE TABLE cimd_cache (
        url TEXT PRIMARY KEY,
        document TEXT NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE TABLE login_attempts (
        key TEXT PRIMARY KEY,
        failures INTEGER NOT NULL DEFAULT 0,
        locked_until REAL NOT NULL DEFAULT 0,
        last_at REAL NOT NULL
    );
    """,
    """
    CREATE TABLE client_assertion_jti (
        client_id TEXT NOT NULL,
        jti TEXT NOT NULL,
        exp REAL NOT NULL,
        PRIMARY KEY (client_id, jti)
    );
    CREATE INDEX idx_assertion_jti_exp ON client_assertion_jti(exp);
    """,
]


class Database:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._migrate()

    def _migrate(self) -> None:
        current = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
            self._conn.executescript("BEGIN;" + script + f"PRAGMA user_version={version};COMMIT;")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a write statement and return the affected row count."""
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def purge(self, now: float, dcr_expiry_days: int) -> dict[str, int]:
        """Delete expired rows. Used and revoked refresh rows stay until expiry (reuse detection)."""
        stale_clients = now - dcr_expiry_days * 86400
        return {
            "auth_codes": self.execute("DELETE FROM auth_codes WHERE expires_at < ?", (now,)),
            "access_tokens": self.execute("DELETE FROM access_tokens WHERE expires_at < ?", (now,)),
            "refresh_tokens": self.execute("DELETE FROM refresh_tokens WHERE expires_at < ?", (now,)),
            "sessions": self.execute("DELETE FROM sessions WHERE expires_at < ?", (now,)),
            "cimd_cache": self.execute("DELETE FROM cimd_cache WHERE expires_at < ?", (now,)),
            "client_assertion_jti": self.execute("DELETE FROM client_assertion_jti WHERE exp < ?", (now,)),
            "login_attempts": self.execute(
                "DELETE FROM login_attempts WHERE last_at < ? AND locked_until < ?", (now - 86400, now)
            ),
            "clients": self.execute(
                "DELETE FROM clients WHERE token_issued = 0 AND created_at < ?", (stale_clients,)
            ),
        }
