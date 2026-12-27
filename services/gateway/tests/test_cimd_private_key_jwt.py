"""CIMD clients with private_key_jwt (ChatGPT) at /token and /revoke, and their key handling."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from gateway.app import create_app
from gateway.oauth.cimd import CimdError, auth_profile, fetch_cimd, parse_document
from gateway.oauth.jwks import JwksStore, parse_jwks
from tests.conftest import BASE, CHATGPT_REDIRECT, VERIFIER, auth_params, exchange, get_code, register_client

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://chatgpt.com/oauth/client.json"
JWKS_URL = "https://chatgpt.com/oauth/jwks.json"
TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
CHATGPT_DOC = (FIXTURES / "chatgpt_client.json").read_bytes()

RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
RSA_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())


def public_jwk(key: Any, kid: str, **extra: Any) -> dict[str, Any]:
    algorithm = RSAAlgorithm if isinstance(key, rsa.RSAPrivateKey) else ECAlgorithm
    jwk = json.loads(algorithm.to_jwk(key.public_key()))
    return {**jwk, "kid": kid, "use": "sig", **extra}


def jwks_bytes(*keys: dict[str, Any]) -> bytes:
    return json.dumps({"keys": list(keys)}).encode()


def default_jwks() -> bytes:
    return jwks_bytes(public_jwk(RSA_KEY, "k-rsa"), public_jwk(EC_KEY, "k-ec"))


def client_doc(**over: Any) -> bytes:
    doc = json.loads(CHATGPT_DOC)
    doc.update(over)
    return json.dumps({k: v for k, v in doc.items() if v is not None}).encode()


def assertion(now: float, *, key: Any = RSA_KEY, alg: str = "RS256", kid: str | None = "k-rsa",
              drop: tuple[str, ...] = (), headers: dict[str, Any] | None = None, **claims: Any) -> str:
    body: dict[str, Any] = {"iss": URL, "sub": URL, "aud": f"{BASE}/token", "iat": now, "exp": now + 120,
                            "jti": uuid.uuid4().hex}
    body.update(claims)
    for name in drop:
        body.pop(name, None)
    head = dict(headers or {})
    if kid is not None:
        head["kid"] = kid
    return jwt.encode(body, key, algorithm=alg, headers=head)


def b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


class Env:
    def __init__(self, app: Any, client: httpx.AsyncClient, docs: dict[str, bytes], fetches: list[str]) -> None:
        self.app, self.client, self.docs, self.fetches = app, client, docs, fetches

    @property
    def now(self) -> float:
        return float(self.app.state.clock())

    def sign(self, **kw: Any) -> str:
        return assertion(self.now, **kw)

    async def exchange(self, token: str | None, *, grant_code: str | None = None, **over: Any) -> httpx.Response:
        code = grant_code or await get_code(self.client, URL)
        extra: dict[str, Any] = {} if token is None else {"client_assertion": token, "client_assertion_type": TYPE}
        data: dict[str, Any] = {"grant_type": "authorization_code", "client_id": URL, "code": code,
                                "redirect_uri": CHATGPT_REDIRECT, "code_verifier": VERIFIER,
                                "resource": f"{BASE}/mcp", **extra, **over}
        return await self.client.post("/token", data={k: v for k, v in data.items() if v is not None})


@pytest.fixture
def logs(env: Env) -> list[str]:
    return env.logs


@pytest.fixture
async def env(settings: Any, clock: Any) -> AsyncIterator[Env]:
    docs: dict[str, bytes] = {URL: CHATGPT_DOC, JWKS_URL: default_jwks()}
    fetches: list[str] = []

    async def fetcher(url: str, max_bytes: int) -> bytes:
        fetches.append(url)
        if url not in docs:
            raise CimdError("not found")
        return docs[url]

    app = create_app(settings, clock=clock, cimd_fetcher=fetcher)
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    logging.getLogger("gateway").addHandler(Capture(logging.DEBUG))  # after create_app resets handlers
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=BASE, follow_redirects=False) as c:
        e = Env(app, c, docs, fetches)
        e.logs = records
        yield e
    app.state.db.close()


# ---- document parsing ----

def test_parse_accepts_the_chatgpt_document() -> None:
    doc = parse_document(URL, CHATGPT_DOC)
    profile = auth_profile(doc)
    assert profile.methods == ("none", "private_key_jwt")
    assert profile.algs == ("RS256",) and profile.jwks_uri == JWKS_URL


def test_chatgpt_public_jwks_fixture_is_accepted() -> None:
    keys = parse_jwks((FIXTURES / "chatgpt_jwks_public.json").read_bytes())
    assert keys[0]["kid"].startswith("cimd-") and keys[0]["kty"] == "RSA"


def base_doc(**over: Any) -> bytes:
    body = {"client_id": URL, "redirect_uris": [CHATGPT_REDIRECT]}
    body.update(over)
    return json.dumps(body).encode()


def test_parse_accepts_none_variants() -> None:
    assert auth_profile(parse_document(URL, base_doc(token_endpoint_auth_method="none"))).methods == ("none",)
    assert auth_profile(parse_document(URL, base_doc())).methods == ("none",)  # absent means none, not basic
    both = base_doc(token_endpoint_auth_method="client_assertion_x",
                    token_endpoint_auth_methods_supported=["tls_client_auth", "none"])
    assert auth_profile(parse_document(URL, both)).methods == ("none",)


@pytest.mark.parametrize("over", [
    {"token_endpoint_auth_method": "client_secret_basic"},
    {"token_endpoint_auth_method": "client_secret_post"},
    {"token_endpoint_auth_method": "client_secret_jwt", "jwks_uri": JWKS_URL},
    {"token_endpoint_auth_methods_supported": ["none", "client_secret_basic"]},
    {"token_endpoint_auth_method": "private_key_jwt"},  # no jwks_uri
    {"token_endpoint_auth_method": "private_key_jwt", "jwks": {"keys": []}},  # inline jwks unsupported
    {"token_endpoint_auth_method": "private_key_jwt", "jwks_uri": JWKS_URL, "jwks": {"keys": []}},
    {"token_endpoint_auth_method": "private_key_jwt", "jwks_uri": "http://chatgpt.com/jwks.json"},
    {"token_endpoint_auth_method": "private_key_jwt", "jwks_uri": JWKS_URL, "token_endpoint_auth_signing_alg": "HS256"},
    {"token_endpoint_auth_method": "none", "client_secret": "x"},
    {"token_endpoint_auth_method": ["none"]},
    {"token_endpoint_auth_method": "tls_client_auth"},
])
def test_parse_rejects(over: dict[str, Any]) -> None:
    with pytest.raises(CimdError):
        parse_document(URL, base_doc(**over))


def test_unusable_private_key_jwt_is_dropped_when_none_is_offered() -> None:
    doc = base_doc(token_endpoint_auth_methods_supported=["none", "private_key_jwt"])  # no jwks_uri
    assert auth_profile(parse_document(URL, doc)).methods == ("none",)


def test_signing_alg_defaults_to_rs256_and_es256() -> None:
    doc = base_doc(token_endpoint_auth_method="private_key_jwt", jwks_uri=JWKS_URL)
    assert auth_profile(parse_document(URL, doc)).algs == ("RS256", "ES256")


# ---- authorize and full flows ----

async def test_authorize_accepts_the_chatgpt_client(env: Env) -> None:
    page = await env.client.get("/authorize", params=auth_params(URL))
    assert page.status_code == 200 and "Klien tidak dikenal" not in page.text
    assert JWKS_URL not in env.fetches  # jwks is fetched lazily, not at authorize time


async def test_rs256_full_flow_with_refresh_rotation(env: Env) -> None:
    r = await env.exchange(env.sign())
    assert r.status_code == 200, r.text
    first = r.json()["refresh_token"]
    refresh = {"grant_type": "refresh_token", "client_id": URL, "client_assertion_type": TYPE}
    r2 = await env.client.post("/token", data={**refresh, "refresh_token": first, "client_assertion": env.sign()})
    assert r2.status_code == 200 and r2.json()["refresh_token"] != first
    reuse = await env.client.post("/token", data={**refresh, "refresh_token": first, "client_assertion": env.sign()})
    assert reuse.status_code == 400 and reuse.json()["error"] == "invalid_grant"
    after = await env.client.post("/token", data={**refresh, "refresh_token": r2.json()["refresh_token"],
                                                   "client_assertion": env.sign()})
    assert after.status_code == 400  # reuse detection revoked the family


async def test_es256_flow(env: Env) -> None:
    r = await env.exchange(env.sign(key=EC_KEY, alg="ES256", kid="k-ec"))
    assert r.status_code == 401  # the ChatGPT document declares RS256 only
    env.docs[URL] = client_doc(token_endpoint_auth_signing_alg=None)
    env.app.state.db.execute("DELETE FROM cimd_cache")
    ok = await env.exchange(env.sign(key=EC_KEY, alg="ES256", kid="k-ec"))
    assert ok.status_code == 200, ok.text


async def test_assertion_without_kid_tries_matching_keys(env: Env) -> None:
    assert (await env.exchange(env.sign(kid=None))).status_code == 200


async def test_client_id_may_be_omitted(env: Env) -> None:
    assert (await env.exchange(env.sign(), client_id=None)).status_code == 200


async def test_pkce_is_still_required(env: Env) -> None:
    r = await env.exchange(env.sign(), code_verifier="x" * 50)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("claims", [
    {"iss": "https://other.example/c.json"},
    {"sub": "https://other.example/c.json"},
    {"aud": "https://evil.example/token"},
    {"aud": ["https://evil.example/token"]},
    {"aud": 5},
    {"exp": 1_700_000_000 - 100},
    {"exp": "soon"},
    {"iat": 1_700_000_000 + 100, "exp": 1_700_000_000 + 200},
    {"nbf": 1_700_000_000 + 100},
    {"iat": 1_700_000_000, "exp": 1_700_000_000 + 3600},
    {"exp": 1_700_000_000 + 3600, "iat": None},
    {"jti": ""},
    {"jti": 7},
])
async def test_bad_claims_are_rejected(env: Env, claims: dict[str, Any]) -> None:
    claims = {k: v for k, v in claims.items() if v is not None}
    drop = ("iat",) if "iat" not in claims else ()
    r = await env.exchange(env.sign(drop=drop, **claims))
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"


@pytest.mark.parametrize("drop", [("exp",), ("jti",), ("iss",), ("sub",), ("aud",)])
async def test_missing_claims_are_rejected(env: Env, drop: tuple[str, ...]) -> None:
    assert (await env.exchange(env.sign(drop=drop))).status_code == 401


async def test_issuer_and_audience_list_are_accepted_as_audience(env: Env) -> None:
    assert (await env.exchange(env.sign(aud=BASE))).status_code == 200
    assert (await env.exchange(env.sign(aud=["https://x.example", f"{BASE}/token"]))).status_code == 200


async def test_wrong_signature(env: Env) -> None:
    assert (await env.exchange(env.sign(key=RSA_OTHER))).status_code == 401


async def test_clock_skew_is_honoured(env: Env) -> None:
    ok = await env.exchange(env.sign(iat=env.now + 20, exp=env.now + 140))
    assert ok.status_code == 200
    late = await env.exchange(env.sign(exp=env.now - 20))
    assert late.status_code == 200


async def test_mismatched_client_id_param(env: Env) -> None:
    env.docs["https://chatgpt.com/other.json"] = client_doc(client_id="https://chatgpt.com/other.json")
    code = await get_code(env.client, URL)
    r = await exchange(env.client, "https://chatgpt.com/other.json", code,
                       client_assertion=env.sign(), client_assertion_type=TYPE)
    assert r.status_code == 401


async def test_replayed_jti_is_rejected(env: Env) -> None:
    token = env.sign(jti="fixed-jti")
    assert (await env.exchange(token)).status_code == 200
    second = await env.exchange(token)
    assert second.status_code == 401 and second.json()["error"] == "invalid_client"


async def test_concurrent_replay_lets_exactly_one_through(env: Env) -> None:
    codes = [await get_code(env.client, URL), await get_code(env.client, URL)]
    token = env.sign()
    results = await asyncio.gather(*(env.exchange(token, grant_code=c) for c in codes))
    assert sorted(r.status_code for r in results) == [200, 401]


async def test_unverified_assertions_do_not_fill_the_jti_table(env: Env) -> None:
    for _ in range(5):
        await env.exchange(env.sign(key=RSA_OTHER))
    assert env.app.state.db.one("SELECT COUNT(*) n FROM client_assertion_jti")["n"] == 0


async def test_jti_rows_are_capped_per_client_and_purged(env: Env, monkeypatch: Any) -> None:
    from gateway.oauth import client_auth

    monkeypatch.setattr(client_auth, "MAX_LIVE_JTI_PER_CLIENT", 2)
    assert (await env.exchange(env.sign())).status_code == 200
    assert (await env.exchange(env.sign())).status_code == 200
    assert (await env.exchange(env.sign())).status_code == 401
    env.app.state.clock.now += 1000
    removed = env.app.state.db.purge(env.now, 1)
    assert removed["client_assertion_jti"] == 2


async def test_alg_none_is_rejected(env: Env) -> None:
    valid = env.sign()
    claims = jwt.decode(valid, options={"verify_signature": False})
    forged = f"{b64({'alg': 'none', 'kid': 'k-rsa'})}.{b64(claims)}."
    assert (await env.exchange(forged)).status_code == 401


async def test_hs256_with_a_client_controlled_secret_is_rejected(env: Env) -> None:
    forged = jwt.encode({"iss": URL, "sub": URL, "aud": f"{BASE}/token", "exp": env.now + 60, "jti": "h1"},
                        "s" * 64, algorithm="HS256", headers={"kid": "k-rsa"})
    assert (await env.exchange(forged)).status_code == 401
    env.docs[URL] = client_doc(token_endpoint_auth_signing_alg="HS256")
    env.app.state.db.execute("DELETE FROM cimd_cache")
    assert (await env.exchange(forged)).status_code == 401


async def test_alg_not_declared_by_the_client_is_rejected(env: Env) -> None:
    r = await env.exchange(env.sign(key=EC_KEY, alg="ES256", kid="k-ec"))  # document declares RS256
    assert r.status_code == 401


@pytest.mark.parametrize("headers", [{"typ": "at+jwt"}, {"crit": ["exp"]}])
async def test_bad_headers_are_rejected(env: Env, headers: dict[str, Any]) -> None:
    assert (await env.exchange(env.sign(headers=headers))).status_code == 401


async def test_typ_client_authentication_jwt_is_accepted(env: Env) -> None:
    ok = await env.exchange(env.sign(headers={"typ": "client-authentication+jwt"}))
    assert ok.status_code == 200


async def test_unknown_kid_refetches_once_per_interval_then_fails(env: Env) -> None:
    assert (await env.exchange(env.sign())).status_code == 200
    assert env.fetches.count(JWKS_URL) == 1
    assert (await env.exchange(env.sign(kid="new"))).status_code == 401
    assert env.fetches.count(JWKS_URL) == 1  # inside the refetch interval: no new fetch
    env.app.state.clock.now += 61
    assert (await env.exchange(env.sign(kid="new"))).status_code == 401
    assert env.fetches.count(JWKS_URL) == 2  # exactly one forced refetch


async def test_key_rotation_picks_up_the_new_key(env: Env) -> None:
    assert (await env.exchange(env.sign())).status_code == 200
    env.docs[JWKS_URL] = jwks_bytes(public_jwk(RSA_OTHER, "k-new"))
    env.app.state.clock.now += 61
    ok = await env.exchange(env.sign(key=RSA_OTHER, kid="k-new"))
    assert ok.status_code == 200, ok.text


async def test_jwks_failure_is_invalid_client_and_negative_cached(env: Env) -> None:
    del env.docs[JWKS_URL]
    assert (await env.exchange(env.sign())).status_code == 401
    assert (await env.exchange(env.sign())).status_code == 401
    assert env.fetches.count(JWKS_URL) == 1
    env.docs[JWKS_URL] = default_jwks()
    env.app.state.clock.now += 61
    assert (await env.exchange(env.sign())).status_code == 200


async def test_jwks_with_private_material_is_rejected(env: Env) -> None:
    leaky = public_jwk(RSA_KEY, "k-rsa", d="AAAA")
    env.docs[JWKS_URL] = jwks_bytes(leaky)
    assert (await env.exchange(env.sign())).status_code == 401


def test_jwks_shape_checks() -> None:
    good = public_jwk(RSA_KEY, "a")
    for raw in (b"not json", b"[]", b'{"keys": "x"}', b'{"keys": []}',
                jwks_bytes(*[public_jwk(RSA_KEY, str(i)) for i in range(21)]),
                jwks_bytes({**good, "use": "enc"}), jwks_bytes({**good, "kty": "oct", "k": "AA"}),
                jwks_bytes({**public_jwk(EC_KEY, "e"), "crv": "P-384"}),
                jwks_bytes({**good, "alg": "RS512"}),
                jwks_bytes({**good, "n": "AQAB"})):  # 1024-bit-or-smaller modulus
        with pytest.raises(CimdError):
            parse_jwks(raw)
    assert [k["kid"] for k in parse_jwks(jwks_bytes(good, {**good, "use": "enc", "kid": "b"}, "junk"))] == ["a"]  # unusable keys are skipped


async def test_jwks_fetch_is_ssrf_checked_and_size_limited() -> None:
    async def private(host: str, port: int) -> list[str]:
        return ["10.0.0.5"]

    store = JwksStore(lambda: partial(fetch_cimd, resolver=private), lambda: 0.0, 3600, 65536)
    with pytest.raises(CimdError):
        await store.keys(JWKS_URL)
    with pytest.raises(CimdError):
        await store.keys("https://127.0.0.1/jwks.json")

    async def public(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    big = httpx.MockTransport(lambda r: httpx.Response(200, headers={"content-type": "application/json"},
                                                       content=b'{"keys":[' + b" " * 70000 + b"]}"))
    store = JwksStore(lambda: partial(fetch_cimd, resolver=public, transport=big), lambda: 0.0, 3600, 65536)
    with pytest.raises(CimdError):
        await store.keys(JWKS_URL)


async def test_jwks_on_a_blocked_host_fails_the_assertion(env: Env) -> None:
    async def private(host: str, port: int) -> list[str]:
        return ["169.254.169.254"]

    real = env.app.state.cimd_fetcher

    async def routed(url: str, max_bytes: int) -> bytes:
        if url == JWKS_URL:
            return await fetch_cimd(url, max_bytes, resolver=private)
        return await real(url, max_bytes)

    env.app.state.cimd_fetcher = routed
    assert (await env.exchange(env.sign())).status_code == 401


# ---- request-level authentication matrix ----

async def test_wrong_or_missing_assertion_type(env: Env) -> None:
    for over in ({"client_assertion_type": "urn:bad"}, {"client_assertion_type": None}):
        r = await env.exchange(env.sign(), **over)
        assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = await env.exchange(None, client_assertion_type=TYPE)
    assert r.status_code == 400


async def test_assertion_plus_secret_is_invalid_request(env: Env) -> None:
    r = await env.exchange(env.sign(), client_secret="s")
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    code = await get_code(env.client, URL)
    basic = base64.b64encode(f"{URL}:s".encode()).decode()
    r = await env.client.post("/token", headers={"authorization": f"Basic {basic}"}, data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": CHATGPT_REDIRECT,
        "code_verifier": VERIFIER, "client_assertion": env.sign(), "client_assertion_type": TYPE})
    assert r.status_code == 400


async def test_none_fallback_when_none_is_supported(env: Env) -> None:
    r = await env.exchange(None)
    assert r.status_code == 200, r.text
    bad = await env.exchange(None, client_secret="s")  # a secret sent to a CIMD client is an error
    assert bad.status_code == 401


async def test_private_key_jwt_only_client_needs_an_assertion(env: Env) -> None:
    env.docs[URL] = client_doc(token_endpoint_auth_methods_supported=["private_key_jwt"])
    r = await env.exchange(None)
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    assert (await env.exchange(env.sign())).status_code == 200


async def test_none_only_client_cannot_use_an_assertion(env: Env) -> None:
    env.docs[URL] = client_doc(token_endpoint_auth_method="none", token_endpoint_auth_methods_supported=None,
                               jwks_uri=None, token_endpoint_auth_signing_alg=None)
    assert (await env.exchange(env.sign())).status_code == 401
    assert (await env.exchange(None)).status_code == 200


async def test_dcr_clients_are_unchanged_and_cannot_use_assertions(env: Env) -> None:
    c = env.client
    reg = await register_client(c, token_endpoint_auth_method="client_secret_post")
    code = await get_code(c, reg["client_id"])
    ok = await exchange(c, reg["client_id"], code, client_secret=reg["client_secret"])
    assert ok.status_code == 200
    code = await get_code(c, reg["client_id"])
    bad = await exchange(c, reg["client_id"], code, client_assertion=env.sign(), client_assertion_type=TYPE)
    assert bad.status_code == 401
    pub = await register_client(c)
    assert (await exchange(c, pub["client_id"], await get_code(c, pub["client_id"]))).status_code == 200


async def test_revocation_accepts_an_assertion(env: Env) -> None:
    refresh = (await env.exchange(env.sign())).json()["refresh_token"]
    r = await env.client.post("/revoke", data={"token": refresh, "client_id": URL, "client_assertion": env.sign(),
                                               "client_assertion_type": TYPE})
    assert r.status_code == 200
    denied = await env.client.post("/revoke", data={"token": refresh, "client_id": URL,
                                                    "client_assertion": env.sign(key=RSA_OTHER),
                                                    "client_assertion_type": TYPE})
    assert denied.status_code == 401


async def test_metadata_advertises_private_key_jwt(env: Env) -> None:
    meta = (await env.client.get("/.well-known/oauth-authorization-server")).json()
    assert {"none", "private_key_jwt"} <= set(meta["token_endpoint_auth_methods_supported"])
    assert meta["token_endpoint_auth_signing_alg_values_supported"] == ["RS256", "ES256"]
    assert "private_key_jwt" in meta["revocation_endpoint_auth_methods_supported"]
    assert meta["client_id_metadata_document_supported"] is True


async def test_logs_never_contain_assertions_keys_or_tokens(env: Env, logs: list[str]) -> None:
    good = env.sign()
    bad = env.sign(key=RSA_OTHER)
    ok = await env.exchange(good)
    await env.exchange(bad)
    await env.exchange(good)
    del env.docs[JWKS_URL]
    env.app.state.clock.now += 4000
    await env.exchange(env.sign())
    text = "\n".join(logs)
    jwks_n = json.loads(default_jwks())["keys"][0]["n"]
    secrets_ = [good, bad, jwks_n, ok.json()["access_token"], ok.json()["refresh_token"], "chatgpt.com/oauth/jwks"]
    assert "client assertion rejected" in text
    assert not any(s in text for s in secrets_)


def test_config_bounds(tmp_path: Path) -> None:
    from gateway.config import ConfigError, Settings
    from tests.conftest import make_env

    s = Settings.from_env(make_env(tmp_path))
    assert (s.jwks_cache_ttl, s.jwks_max_bytes, s.client_assertion_max_lifetime) == (3600, 65536, 300)
    for name, value in (("JWKS_CACHE_TTL_SECONDS", "1"), ("JWKS_MAX_BYTES", "10"),
                        ("CLIENT_ASSERTION_MAX_LIFETIME_SECONDS", "99999")):
        with pytest.raises(ConfigError):
            Settings.from_env(make_env(tmp_path, **{name: value}))
