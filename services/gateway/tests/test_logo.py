from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from gateway.app import create_app
from gateway.config import Settings
from gateway.oauth.cimd import CimdError
from gateway.oauth.logo import LogoCache, fetch_logo, sniff_raster
from tests.conftest import BASE, Clock, auth_params, hidden, login_and_consent, make_env, register_client

DOC = (Path(__file__).parent / "fixtures" / "chatgpt_client.json").read_bytes()
CLIENT_ID = "https://chatgpt.com/oauth/client.json"
LOGO_URL = "https://persistent.oaistatic.com/sonic/misc/openai-logo.png"
KEY = hashlib.sha256(LOGO_URL.encode()).hexdigest()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class Env:
    def __init__(self, tmp_path: Path, logo: Any) -> None:
        self.clock = Clock()
        self.calls = 0

        async def cimd(url: str, max_bytes: int) -> bytes:
            return DOC

        async def logos(url: str, max_bytes: int) -> bytes:
            self.calls += 1
            result = logo(url) if callable(logo) else logo
            if isinstance(result, BaseException):
                raise result
            if result == "hang":
                await asyncio.sleep(30)
            return result

        self.app = create_app(Settings.from_env(make_env(tmp_path)), clock=self.clock,
                              cimd_fetcher=cimd, logo_fetcher=logos)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=BASE)


@pytest.fixture
def make_env_(tmp_path: Path) -> Any:
    made: list[Env] = []

    def factory(logo: Any) -> Env:
        made.append(Env(tmp_path, logo))
        return made[-1]

    yield factory


async def consent(env: Env, cid: str = CLIENT_ID) -> httpx.Response:
    return await login_and_consent(env.client, auth_params(cid))


async def test_valid_png_shown_and_served(make_env_: Any) -> None:
    env = make_env_(PNG)
    page = await consent(env)
    assert f'src="/client-logo/{KEY}"' in page.text and "img-src 'self'" in page.headers["content-security-policy"]
    r = await env.client.get(f"/client-logo/{KEY}")
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r.headers["cache-control"] == "private, max-age=3600"
    assert LOGO_URL not in page.text


@pytest.mark.parametrize("payload", [
    b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html>x</html>" + b"\x00" * 20, b"",
    b"x" * (256 * 1024 + 1), CimdError("boom"), "hang",
])
async def test_bad_logo_falls_back_and_flow_completes(make_env_: Any, payload: Any) -> None:
    env = make_env_(payload)
    page = await consent(env)
    assert page.status_code == 200 and "<img src=\"/client-logo" not in page.text and 'class="avatar"' in page.text
    assert (await env.client.get(f"/client-logo/{KEY}")).status_code == 404
    form = hidden(page.text)
    form["action"] = "approve"
    done = await env.client.post("/authorize", data=form)
    assert done.status_code == 303 and "code=" in done.headers["location"]


async def test_dcr_client_never_gets_img(make_env_: Any) -> None:
    env = make_env_(PNG)
    reg = await register_client(env.client)
    page = await login_and_consent(env.client, auth_params(reg["client_id"]))
    assert "/client-logo/" not in page.text and env.calls == 0


async def test_unknown_and_malformed_keys_404(make_env_: Any) -> None:
    env = make_env_(PNG)
    for key in ("0" * 64, "abc", "A" * 64, "g" * 64):
        assert (await env.client.get(f"/client-logo/{key}")).status_code == 404


async def test_failure_is_negative_cached_and_success_cached(make_env_: Any) -> None:
    env = make_env_(CimdError("x"))
    await consent(env)
    await consent(env)
    assert env.calls == 1
    ok = make_env_(PNG)
    await consent(ok)
    await consent(ok)
    assert ok.calls == 1


async def test_ttl_expiry(make_env_: Any) -> None:
    env = make_env_(PNG)
    await consent(env)
    env.clock.now += 3601
    assert (await env.client.get(f"/client-logo/{KEY}")).status_code == 404


def test_cache_caps() -> None:
    cache = LogoCache(Clock())
    for i in range(70):
        cache.put(f"{i:064x}", PNG, "image/png")
    assert len(cache.items) == 64 and cache.get(f"{0:064x}") is None and cache.get(f"{69:064x}")
    big = LogoCache(Clock())
    for i in range(20):
        big.put(f"{i:064x}", PNG + b"\x00" * (400 * 1024), "image/png")
    assert big.total <= 4 * 1024 * 1024 and len(big.items) < 11


def test_sniff() -> None:
    assert sniff_raster(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert sniff_raster(b"GIF89a....") == "image/gif" and sniff_raster(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert sniff_raster(b"<svg") is None


def transport(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def resolver_for(ip: str) -> Any:
    async def resolve(host: str, port: int) -> list[str]:
        return [ip]
    return resolve


@pytest.mark.parametrize("ip", ["10.0.0.1", "127.0.0.1", "169.254.169.254"])
async def test_fetch_rejects_private_ip(ip: str) -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, content=PNG)

    with pytest.raises(CimdError):
        await fetch_logo(LOGO_URL, resolver=await resolver_for(ip), transport=transport(handler))
    assert not called


async def test_fetch_ok_pins_ip_with_host_and_query() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=PNG, headers={"content-type": "text/html"})

    data = await fetch_logo(LOGO_URL + "?v=1", resolver=await resolver_for("93.184.216.34"), transport=transport(handler))
    assert data == PNG and seen[0].url.host == "93.184.216.34" and seen[0].headers["host"] == "persistent.oaistatic.com"
    assert seen[0].url.query == b"v=1"


@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"location": "https://evil.example/x.png"}),
    httpx.Response(200, content=b"<svg/>", headers={"content-type": "image/png"}),
    httpx.Response(200, content=b"<html>" + b"\x00" * 20, headers={"content-type": "image/png"}),
    httpx.Response(200, content=PNG + b"x" * (256 * 1024)),
    httpx.Response(404),
])
async def test_fetch_rejects(response: httpx.Response) -> None:
    with pytest.raises(CimdError):
        await fetch_logo(LOGO_URL, resolver=await resolver_for("93.184.216.34"),
                         transport=transport(lambda r: response))


@pytest.mark.parametrize("url", ["http://a.example/x.png", "https://u:p@a.example/x.png", "https://a.example:8443/x.png"])
async def test_fetch_rejects_bad_urls(url: str) -> None:
    with pytest.raises(CimdError):
        await fetch_logo(url, resolver=await resolver_for("93.184.216.34"))


async def test_logo_url_not_logged(make_env_: Any, caplog: Any) -> None:
    env = make_env_(CimdError("x"))
    with caplog.at_level(logging.DEBUG):
        await consent(env)
    assert "oaistatic" not in caplog.text and "logo.png" not in caplog.text
