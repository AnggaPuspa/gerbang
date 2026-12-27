from __future__ import annotations

import os

# Most assertions use the Indonesian catalog; tests/test_i18n.py covers English.
os.environ["GERBANG_LANG"] = "id"

import html as htmllib
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from gateway.app import create_app
from gateway.config import Settings
from gateway.hashpw import hash_password
from gateway.oauth.pkce import challenge_for

BASE = "https://mcp.example.com"
PASSWORD = "correct horse battery staple"
CHATGPT_REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
VERIFIER = "v" * 50


class Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = {
        "PUBLIC_BASE_URL": BASE,
        "OWNER_PASSWORD_HASH": hash_password(PASSWORD, n=2**4),
        "SESSION_SECRET": "s" * 40,
        "UPSTREAM_API_KEY": "upstream-secret-key-value",
        "STATIC_API_KEYS": "static-key-0123456789abcdefghij",
        "STATE_DIR": str(tmp_path / "state"),
        # The shipped default is read-only (no retain); most tests exercise the write path.
        "TOOL_ALLOWLIST": "list_banks,recall,reflect,retain",
        "STATIC_KEY_TOOL_POLICY": "full",
    }
    env.update(overrides)
    return env


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings.from_env(make_env(tmp_path))


@pytest.fixture
def fetcher_docs() -> dict[str, bytes]:
    return {}


@pytest.fixture
def app(settings: Settings, clock: Clock, fetcher_docs: dict[str, bytes]) -> Any:
    async def fetcher(url: str, max_bytes: int) -> bytes:
        from gateway.oauth.cimd import CimdError

        if url not in fetcher_docs:
            raise CimdError("not found")
        return fetcher_docs[url]

    return create_app(settings, clock=clock, cimd_fetcher=fetcher)


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE, follow_redirects=False) as c:
        yield c
    app.state.db.close()


async def register_client(c: httpx.AsyncClient, **extra: Any) -> dict[str, Any]:
    body = {"redirect_uris": [CHATGPT_REDIRECT], "client_name": "Test", **extra}
    r = await c.post("/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def auth_params(client_id: str, **over: str) -> dict[str, str]:
    params = {
        "client_id": client_id, "redirect_uri": CHATGPT_REDIRECT, "response_type": "code",
        "code_challenge": challenge_for(VERIFIER), "code_challenge_method": "S256",
        "state": "st-1", "resource": f"{BASE}/mcp", "scope": "mcp",
    }
    params.update(over)
    return {k: v for k, v in params.items() if v is not None}


def hidden(html: str) -> dict[str, str]:
    return {k: htmllib.unescape(v) for k, v in re.findall(r'name="([^"]+)" value="([^"]*)"', html)}


async def login_and_consent(c: httpx.AsyncClient, params: dict[str, str], password: str = PASSWORD) -> httpx.Response:
    page = await c.get("/authorize", params=params)
    assert page.status_code == 200, page.text
    form = hidden(page.text)
    form.update(action="login", password=password)
    return await c.post("/authorize", data=form)


async def get_code(c: httpx.AsyncClient, client_id: str, **over: str) -> str:
    consent = await login_and_consent(c, auth_params(client_id, **over))
    assert consent.status_code == 200, consent.text
    form = hidden(consent.text)
    form["action"] = "approve"
    done = await c.post("/authorize", data=form)
    assert done.status_code == 303
    query = parse_qs(urlsplit(done.headers["location"]).query)
    assert query["iss"] == [BASE] and query["state"] == ["st-1"]
    return query["code"][0]


async def exchange(c: httpx.AsyncClient, client_id: str, code: str, **over: str) -> httpx.Response:
    data = {"grant_type": "authorization_code", "client_id": client_id, "code": code,
            "redirect_uri": CHATGPT_REDIRECT, "code_verifier": VERIFIER, "resource": f"{BASE}/mcp"}
    data.update(over)
    return await c.post("/token", data={k: v for k, v in data.items() if v is not None})


# ---- proxy fixtures ----
STATIC_KEY = "static-key-0123456789abcdefghij"
UPSTREAM_KEY = "upstream-secret-key-value"


def add_token(app: Any, token: str, *, resource: str = f"{BASE}/mcp", expires_in: float = 3600.0,
              client_id: str = "client-1") -> str:
    from gateway.oauth.store import hash_token

    app.state.db.execute(
        "INSERT INTO access_tokens(token_hash, client_id, resource, scope, family_id, expires_at, revoked)"
        " VALUES (?,?,?,?,?,?,0)",
        (hash_token(token), client_id, resource, "mcp", "fam-" + token, app.state.clock() + expires_in),
    )
    return token


@pytest.fixture
def mock() -> Any:
    from tests.upstream_mock import UpstreamMock

    return UpstreamMock(UPSTREAM_KEY)


@pytest.fixture
def make_gateway(tmp_path: Path, clock: Clock, mock: Any) -> Any:
    """Factory returning (app, client) with the upstream mock wired in."""
    from tests.upstream_mock import StreamingASGITransport

    opened: list[Any] = []

    async def factory(**env: str) -> tuple[Any, httpx.AsyncClient]:
        settings = Settings.from_env(make_env(tmp_path, **env))
        upstream = httpx.AsyncClient(transport=StreamingASGITransport(mock), base_url="http://upstream")
        gw = create_app(settings, clock=clock, upstream_client=upstream)
        c = httpx.AsyncClient(transport=StreamingASGITransport(gw), base_url=BASE)
        opened.append((gw, c, upstream))
        return gw, c

    yield factory


@pytest.fixture
async def gw(make_gateway: Any) -> Any:
    return await make_gateway()
