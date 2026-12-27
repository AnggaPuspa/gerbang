from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from gateway.oauth.cimd import CimdError, fetch_cimd, is_public_ip, validate_cimd_url
from tests.conftest import CHATGPT_REDIRECT, auth_params, exchange, get_code

URL = "https://chatgpt.com/oauth/client.json"


def doc(**over: Any) -> bytes:
    body = {"client_id": URL, "client_name": "ChatGPT", "redirect_uris": [CHATGPT_REDIRECT],
            "token_endpoint_auth_method": "none"}
    body.update(over)
    return json.dumps(body).encode()


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
    "224.0.0.1", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",
    "64:ff9b::7f00:1", "2002:7f00:1::1", "not-an-ip",
])
def test_blocked_addresses(ip: str) -> None:
    assert not is_public_ip(ip)


def test_public_addresses() -> None:
    assert is_public_ip("93.184.216.34") and is_public_ip("2606:2800:220:1:248:1893:25c8:1946")


@pytest.mark.parametrize("url", [
    "http://x.example/c.json", "https://x.example", "https://x.example/c.json#f", "https://u@x.example/c.json",
    "https://x.example/a/../c.json", "https://x.example/./c.json", "https://x.example:8443/c.json",
    "https://x.example/c.json?a=1",
])
def test_bad_urls(url: str) -> None:
    with pytest.raises(CimdError):
        validate_cimd_url(url)


async def resolver_for(*addresses: str) -> Any:
    async def resolve(host: str, port: int) -> list[str]:
        return list(addresses)
    return resolve


async def test_fetch_blocks_private_resolution() -> None:
    for addr in ("10.0.0.1", "::ffff:192.168.0.1", "169.254.169.254"):
        with pytest.raises(CimdError):
            await fetch_cimd(URL, 1000, resolver=await resolver_for(addr))
    with pytest.raises(CimdError):  # one private address among public ones is enough to reject
        await fetch_cimd(URL, 1000, resolver=await resolver_for("93.184.216.34", "127.0.0.1"))
    with pytest.raises(CimdError):
        await fetch_cimd("https://127.0.0.1/c.json", 1000)


async def test_fetch_pins_ip_and_rejects_redirect_and_oversize() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/"})
        if request.url.path == "/big":
            return httpx.Response(200, headers={"content-type": "application/json"}, content=b"{" + b" " * 5000)
        if request.url.path == "/html":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"{}")
        return httpx.Response(200, headers={"content-type": "application/json"}, content=b"{}")

    transport = httpx.MockTransport(handler)
    resolver = await resolver_for("93.184.216.34")
    assert await fetch_cimd(URL, 1000, resolver=resolver, transport=transport) == b"{}"
    assert seen[0].url.host == "93.184.216.34" and seen[0].headers["host"] == "chatgpt.com"
    assert seen[0].extensions["sni_hostname"] == "chatgpt.com"
    for path in ("/redirect", "/big", "/html"):
        with pytest.raises(CimdError):
            await fetch_cimd(f"https://chatgpt.com{path}", 1000, resolver=resolver, transport=transport)


async def test_cimd_flow(client: httpx.AsyncClient, fetcher_docs: dict[str, bytes], app: Any) -> None:
    fetcher_docs[URL] = doc()
    code = await get_code(client, URL)
    r = await exchange(client, URL, code)
    assert r.status_code == 200, r.text
    assert "refresh_token" in r.json()
    cached = app.state.db.one("SELECT COUNT(*) n FROM cimd_cache")["n"]
    assert cached == 1
    page = await client.get("/authorize", params=auth_params(URL))
    assert "chatgpt.com" in page.text


async def test_cimd_rejections(client: httpx.AsyncClient, fetcher_docs: dict[str, bytes]) -> None:
    fetcher_docs[URL] = doc(client_id="https://other.example/client.json")
    assert (await client.get("/authorize", params=auth_params(URL))).status_code == 400
    fetcher_docs[URL] = doc(redirect_uris=["https://evil.example/cb"])
    assert (await client.get("/authorize", params=auth_params(URL))).status_code == 400
    fetcher_docs[URL] = doc(token_endpoint_auth_method="client_secret_basic")
    assert (await client.get("/authorize", params=auth_params(URL))).status_code == 400
    fetcher_docs[URL] = doc()
    unlisted = await client.get("/authorize", params=auth_params(URL, redirect_uri="https://chatgpt.com/connector/oauth/abc"))
    assert unlisted.status_code == 400  # allowed by prefix, but not listed in the document
    missing = await client.get("/authorize", params=auth_params("https://nowhere.example/c.json"))
    assert missing.status_code == 400


async def test_fetch_sends_original_host_and_sni_with_pinned_ip() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "application/json"}, content=b"{}")

    await fetch_cimd(URL, 1000, resolver=await resolver_for("93.184.216.34"),
                     transport=httpx.MockTransport(handler))
    request = seen[0]
    assert request.url.host == "93.184.216.34" and request.headers["host"] == "chatgpt.com"
    assert request.extensions["sni_hostname"] == "chatgpt.com"
