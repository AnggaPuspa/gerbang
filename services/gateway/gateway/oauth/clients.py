"""Client lookup: registered (DCR) clients and CIMD clients (URL client_id)."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from starlette.requests import Request

from gateway.db import Database
from gateway.i18n import t
from gateway.oauth.cimd import CimdError, auth_profile, fetch_cimd, parse_document
from gateway.oauth.redirects import validate_redirect_list

CIMD_MAX_CACHE = 86400
CIMD_NEGATIVE_TTL = 60
CIMD_MAX_ROWS = 500


@dataclass(frozen=True)
class Client:
    client_id: str
    name: str
    redirect_uris: tuple[str, ...]
    grant_types: tuple[str, ...]
    auth_method: str
    secret_hash: str | None
    kind: str  # "dcr" or "cimd"
    created_at: float | None = None
    auth_methods: tuple[str, ...] = ()  # CIMD clients: usable subset of none / private_key_jwt
    signing_algs: tuple[str, ...] = ()
    jwks_uri: str | None = None
    logo_uri: str | None = None  # CIMD only; fetched through the logo proxy, never hotlinked

    @property
    def origin(self) -> str:
        if self.kind == "cimd":
            return urlsplit(self.client_id).netloc
        return t("client.origin_dcr")

    @property
    def details(self) -> list[tuple[str, str]]:
        """Facts the owner can compare against what they expect. The name is self-asserted."""
        if self.kind == "cimd":
            return [(t("client.id"), self.client_id)]
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.created_at or 0))
        return [(t("client.id"), self.client_id[:8] + "..."), (t("client.registered"), when)]


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def secret_matches(client: Client, supplied: str) -> bool:
    if not client.secret_hash:
        return False
    return hmac.compare_digest(client.secret_hash.encode(), hash_secret(supplied).encode())


def _clean_name(value: object, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = "".join(c for c in value if c.isprintable())[:100].strip()
    return cleaned or fallback


def _logo_uri(doc: dict) -> str | None:
    value = doc.get("logo_uri")
    return value if isinstance(value, str) and len(value) <= 2048 and value.startswith("https://") else None


async def resolve_client(request: Request, client_id: str) -> Client | None:
    if not client_id or len(client_id) > 2048:
        return None
    if client_id.startswith("https://"):
        return await _cimd_client(request, client_id)
    row = request.app.state.db.one("SELECT * FROM clients WHERE client_id=?", (client_id,))
    if row is None:
        return None
    return Client(row["client_id"], row["client_name"], tuple(json.loads(row["redirect_uris"])),
                  tuple(json.loads(row["grant_types"])), row["auth_method"], row["secret_hash"], "dcr", row["created_at"])


def _cache_has_room(db: Database, now: float) -> bool:
    return db.one("SELECT COUNT(*) AS n FROM cimd_cache WHERE expires_at>?", (now,))["n"] < CIMD_MAX_ROWS


async def _cimd_client(request: Request, url: str) -> Client | None:
    state = request.app.state
    now = state.clock()
    cached = state.db.one("SELECT document FROM cimd_cache WHERE url=? AND expires_at>?", (url, now))
    try:
        if cached is not None:
            doc = json.loads(cached["document"])
            if not isinstance(doc, dict):  # cached failure
                return None
        else:
            fetcher = getattr(state, "cimd_fetcher", None) or fetch_cimd
            doc = parse_document(url, await fetcher(url, state.settings.cimd_max_bytes))
            ttl = min(state.settings.cimd_cache_ttl, CIMD_MAX_CACHE)
            redirects = validate_redirect_list(state.settings, doc.get("redirect_uris"))
            if redirects is None:
                raise CimdError("bad redirect_uris")
            doc["redirect_uris"] = redirects
            if ttl > 0 and _cache_has_room(state.db, now):
                state.db.execute(
                    "INSERT OR REPLACE INTO cimd_cache(url, document, expires_at) VALUES (?,?,?)",
                    (url, json.dumps(doc), now + ttl),
                )
    except CimdError:
        state.log.warning("cimd fetch rejected")
        if cached is None and _cache_has_room(state.db, now):
            state.db.execute("INSERT OR REPLACE INTO cimd_cache(url, document, expires_at) VALUES (?,?,?)",
                             (url, "null", now + CIMD_NEGATIVE_TTL))
        return None
    profile = auth_profile(doc)
    return Client(url, _clean_name(doc.get("client_name"), urlsplit(url).netloc),
                  tuple(doc["redirect_uris"]), ("authorization_code", "refresh_token"),
                  profile.methods[0], None, "cimd", None, profile.methods, profile.algs, profile.jwks_uri, _logo_uri(doc))
