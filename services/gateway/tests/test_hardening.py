from __future__ import annotations

import time
from typing import Any

import httpx

from gateway import sessions
from tests.conftest import (
    CHATGPT_REDIRECT, auth_params, login_and_consent, register_client,
)

ISSUES = sessions.GLOBAL_DELAY_THRESHOLD  # failures that start the global delay


async def test_global_failures_never_lock_the_owner(client: httpx.AsyncClient, app: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(sessions, "GLOBAL_DELAY", 0.0)
    now = app.state.clock()
    for i in range(ISSUES * 2):  # many attackers, one failure each
        sessions.record_failure(app.state.db, f"10.0.{i // 250}.{i % 250}", now)
    assert sessions.locked_seconds(app.state.db, "203.0.113.9", now) == 0
    cid = (await register_client(client))["client_id"]
    assert (await login_and_consent(client, auth_params(cid))).status_code == 200


def test_global_failures_add_delay_only_while_recent() -> None:
    from gateway.db import Database

    db = Database(":memory:")
    now = 1000.0
    assert sessions.global_delay(db, now) == 0
    for i in range(ISSUES):
        sessions.record_failure(db, f"ip{i}", now)
    assert sessions.global_delay(db, now) == sessions.GLOBAL_DELAY
    assert sessions.global_delay(db, now + sessions.DECAY_SECONDS + 1) == 0


def test_failure_counters_decay_after_quiet_window() -> None:
    from gateway.db import Database

    db = Database(":memory:")
    now = 1000.0
    for _ in range(sessions.LOCK_THRESHOLD_IP - 1):
        sessions.record_failure(db, "192.0.2.4", now)
    later = now + sessions.DECAY_SECONDS + 1
    sessions.record_failure(db, "192.0.2.4", later)  # would be the 5th without decay
    assert sessions.locked_seconds(db, "192.0.2.4", later) == 0
    assert db.one("SELECT failures FROM login_attempts WHERE key='ip:192.0.2.4'")["failures"] == 1


def test_ip_lock_still_applies() -> None:
    from gateway.db import Database

    db = Database(":memory:")
    for _ in range(sessions.LOCK_THRESHOLD_IP):
        sessions.record_failure(db, "192.0.2.4", 1000.0)
    assert sessions.locked_seconds(db, "192.0.2.4", 1000.0) > 0
    assert sessions.locked_seconds(db, "192.0.2.8", 1000.0) == 0


async def test_full_dcr_table_does_not_block_for_long(client: httpx.AsyncClient, app: Any, clock: Any) -> None:
    object.__setattr__(app.state.settings, "max_dcr_clients", 2)
    await register_client(client)
    await register_client(client)
    full = await client.post("/register", json={"redirect_uris": [CHATGPT_REDIRECT]})
    assert full.status_code == 429  # nothing is old enough to evict yet
    clock.now += 3601
    ok = await client.post("/register", json={"redirect_uris": [CHATGPT_REDIRECT]})
    assert ok.status_code == 201
    assert app.state.db.one("SELECT COUNT(*) n FROM clients")["n"] == 2


async def test_clients_with_tokens_do_not_count_toward_cap(client: httpx.AsyncClient, app: Any) -> None:
    object.__setattr__(app.state.settings, "max_dcr_clients", 1)
    first = await register_client(client)
    app.state.db.execute("UPDATE clients SET token_issued=1 WHERE client_id=?", (first["client_id"],))
    await register_client(client)
    assert app.state.db.one("SELECT COUNT(*) n FROM clients")["n"] == 2


async def test_unused_clients_expire_after_a_day(client: httpx.AsyncClient, app: Any, clock: Any) -> None:
    assert app.state.settings.dcr_client_expiry_days == 1
    await register_client(client)
    clock.now += 86400 + 1
    await register_client(client)
    assert app.state.db.one("SELECT COUNT(*) n FROM clients")["n"] == 1


async def test_get_authorize_is_rate_limited(client: httpx.AsyncClient) -> None:
    cid = (await register_client(client))["client_id"]
    codes = [(await client.get("/authorize", params=auth_params(cid))).status_code for _ in range(122)]
    assert codes[0] == 200 and codes[-1] == 429


async def test_session_rows_are_bounded(client: httpx.AsyncClient, app: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(sessions, "MAX_SESSIONS", 2)
    cid = (await register_client(client))["client_id"]
    for _ in range(2):
        assert (await client.get("/authorize", params=auth_params(cid))).status_code == 200
        client.cookies.clear()
    assert (await client.get("/authorize", params=auth_params(cid))).status_code == 503


async def test_failed_cimd_fetch_is_negative_cached(client: httpx.AsyncClient, app: Any, clock: Any) -> None:
    url = "https://client.example.org/meta.json"
    calls: list[str] = []

    async def fetcher(u: str, max_bytes: int) -> bytes:
        from gateway.oauth.cimd import CimdError

        calls.append(u)
        raise CimdError("down")

    app.state.cimd_fetcher = fetcher
    for _ in range(3):
        assert (await client.get("/authorize", params=auth_params(url))).status_code == 400
    assert len(calls) == 1
    clock.now += 61
    await client.get("/authorize", params=auth_params(url))
    assert len(calls) == 2


async def test_cimd_cache_rows_are_bounded(client: httpx.AsyncClient, app: Any, monkeypatch: Any) -> None:
    from gateway.oauth import clients

    monkeypatch.setattr(clients, "CIMD_MAX_ROWS", 2)

    async def fetcher(u: str, max_bytes: int) -> bytes:
        from gateway.oauth.cimd import CimdError

        raise CimdError("down")

    app.state.cimd_fetcher = fetcher
    for i in range(5):
        await client.get("/authorize", params=auth_params(f"https://c{i}.example.org/m.json"))
    assert app.state.db.one("SELECT COUNT(*) n FROM cimd_cache")["n"] == 2


async def test_consent_shows_unverified_label_id_and_time(client: httpx.AsyncClient, clock: Any) -> None:
    reg = await register_client(client, client_name="ChatGPT")
    consent = await login_and_consent(client, auth_params(reg["client_id"]))
    text = consent.text
    assert "tidak terverifikasi" in text and reg["client_id"][:8] + "..." in text
    assert f"<dd>{reg['client_id'][:8]}...</dd>" in text  # the visible row shows only the prefix
    assert time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(clock.now)) in text


def test_trust_proxy_is_opt_in(settings: Any) -> None:
    assert settings.trust_proxy is False
