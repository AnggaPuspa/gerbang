"""Owner login sessions (server side rows, signed cookie) and login lockout."""
from __future__ import annotations

import secrets
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import Response

from gateway.config import Settings
from gateway.db import Database
from gateway.security import new_secret, sign_value, unsign_value

LOCK_THRESHOLD_IP = 5
MAX_LOCK_SECONDS = 3600
DECAY_SECONDS = 3600  # a quiet window this long forgets earlier failures
GLOBAL_DELAY_THRESHOLD = 30
GLOBAL_DELAY = 2.0  # seconds added to every login attempt while many failures arrive overall
MAX_SESSIONS = 1000


@dataclass(frozen=True)
class Session:
    sid: str
    csrf: str
    authed: bool


def cookie_name(settings: Settings) -> str:
    return "__Host-gw_session" if settings.is_https else "gw_session"


def create_session(db: Database, now: float, ttl: int, authed: bool = False) -> Session:
    session = Session(secrets.token_urlsafe(32), new_secret(24), authed)
    db.execute(
        "INSERT INTO sessions(sid, csrf, authed, expires_at) VALUES (?,?,?,?)",
        (session.sid, session.csrf, int(authed), now + ttl),
    )
    return session


def load_session(request: Request, settings: Settings, db: Database, now: float) -> Session | None:
    raw = request.cookies.get(cookie_name(settings))
    sid = unsign_value(settings.session_secret, raw) if raw else None
    if not sid:
        return None
    row = db.one("SELECT sid, csrf, authed FROM sessions WHERE sid=? AND expires_at>?", (sid, now))
    return Session(row["sid"], row["csrf"], bool(row["authed"])) if row else None


def drop_session(db: Database, sid: str) -> None:
    db.execute("DELETE FROM sessions WHERE sid=?", (sid,))


def set_cookie(response: Response, settings: Settings, session: Session) -> None:
    response.set_cookie(
        cookie_name(settings),
        sign_value(settings.session_secret, session.sid),
        max_age=settings.session_ttl,
        path="/",
        secure=settings.is_https,
        httponly=True,
        samesite="lax",
    )


def sessions_full(db: Database, now: float) -> bool:
    return db.one("SELECT COUNT(*) AS n FROM sessions WHERE expires_at>?", (now,))["n"] >= MAX_SESSIONS


def locked_seconds(db: Database, ip: str, now: float) -> float:
    """Remaining lock time for this IP (0 when not locked). The global bucket never locks."""
    row = db.one("SELECT locked_until FROM login_attempts WHERE key=?", (f"ip:{ip}",))
    return max(row["locked_until"] - now, 0.0) if row else 0.0


def global_delay(db: Database, now: float) -> float:
    """Extra delay for every login attempt while failures from all sources are high. Never a refusal."""
    row = db.one("SELECT failures, last_at FROM login_attempts WHERE key='global'")
    if row and now - row["last_at"] <= DECAY_SECONDS and row["failures"] >= GLOBAL_DELAY_THRESHOLD:
        return GLOBAL_DELAY
    return 0.0


def _bump(db: Database, key: str, threshold: int | None, now: float) -> None:
    row = db.one("SELECT failures, last_at FROM login_attempts WHERE key=?", (key,))
    failures = (row["failures"] if row and now - row["last_at"] <= DECAY_SECONDS else 0) + 1
    lock = 0.0
    if threshold is not None and failures >= threshold:
        lock = now + min(30 * 2 ** (failures - threshold), MAX_LOCK_SECONDS)
    db.execute(
        "INSERT INTO login_attempts(key, failures, locked_until, last_at) VALUES (?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET failures=excluded.failures, "
        "locked_until=excluded.locked_until, last_at=excluded.last_at",
        (key, failures, lock, now),
    )


def record_failure(db: Database, ip: str, now: float) -> None:
    _bump(db, f"ip:{ip}", LOCK_THRESHOLD_IP, now)
    _bump(db, "global", None, now)


def record_success(db: Database, ip: str) -> None:
    db.execute("DELETE FROM login_attempts WHERE key IN (?, 'global')", (f"ip:{ip}",))
