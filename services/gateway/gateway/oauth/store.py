"""Persistence helpers for codes and tokens. Only SHA-256 hashes of secrets are stored."""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from gateway.db import Database


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class CodeGrant:
    client_id: str
    redirect_uri: str
    code_challenge: str
    resource: str
    scope: str
    family_id: str
    expires_at: float


def create_code(
    db: Database, *, client_id: str, redirect_uri: str, code_challenge: str,
    resource: str, scope: str, now: float, ttl: int,
) -> str:
    code = new_token()
    db.execute(
        "INSERT INTO auth_codes(code_hash, client_id, redirect_uri, code_challenge, resource, scope,"
        " family_id, expires_at) VALUES (?,?,?,?,?,?,?,?)",
        (hash_token(code), client_id, redirect_uri, code_challenge, resource, scope,
         new_token(), now + ttl),
    )
    return code


def consume_code(db: Database, code: str) -> tuple[CodeGrant | None, bool]:
    """Atomically mark a code used. Returns (grant, reused). Reuse revokes the family."""
    h = hash_token(code)
    row = db.one("SELECT * FROM auth_codes WHERE code_hash=?", (h,))
    if row is None:
        return None, False
    grant = CodeGrant(row["client_id"], row["redirect_uri"], row["code_challenge"], row["resource"],
                      row["scope"], row["family_id"], row["expires_at"])
    if db.execute("UPDATE auth_codes SET used=1 WHERE code_hash=? AND used=0", (h,)) == 0:
        revoke_family(db, grant.family_id)
        return grant, True
    return grant, False


def issue_pair(
    db: Database, *, client_id: str, resource: str, scope: str, family_id: str,
    now: float, access_ttl: int, refresh_ttl: int, with_refresh: bool,
) -> dict[str, str | int]:
    access = new_token()
    db.execute(
        "INSERT INTO access_tokens(token_hash, client_id, resource, scope, family_id, expires_at)"
        " VALUES (?,?,?,?,?,?)",
        (hash_token(access), client_id, resource, scope, family_id, now + access_ttl),
    )
    body: dict[str, str | int] = {
        "access_token": access, "token_type": "Bearer", "expires_in": access_ttl, "scope": scope,
    }
    if with_refresh:
        refresh = new_token()
        db.execute(
            "INSERT INTO refresh_tokens(token_hash, family_id, client_id, resource, scope, expires_at)"
            " VALUES (?,?,?,?,?,?)",
            (hash_token(refresh), family_id, client_id, resource, scope, now + refresh_ttl),
        )
        body["refresh_token"] = refresh
    db.execute("UPDATE clients SET token_issued=1 WHERE client_id=?", (client_id,))
    return body


def revoke_family(db: Database, family_id: str) -> None:
    db.execute("UPDATE access_tokens SET revoked=1 WHERE family_id=?", (family_id,))
    db.execute("UPDATE refresh_tokens SET revoked=1 WHERE family_id=?", (family_id,))


def revoke_all(db: Database, delete_clients: bool = False) -> dict[str, int]:
    result = {
        "access_tokens": db.execute("UPDATE access_tokens SET revoked=1 WHERE revoked=0"),
        "refresh_tokens": db.execute("UPDATE refresh_tokens SET revoked=1 WHERE revoked=0"),
        "sessions": db.execute("DELETE FROM sessions"),
        "auth_codes": db.execute("DELETE FROM auth_codes"),
    }
    if delete_clients:
        result["clients"] = db.execute("DELETE FROM clients")
    return result
