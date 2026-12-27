"""Property tests for the URL guard and safe fetching (links.py)."""
from __future__ import annotations

import asyncio
import ipaddress

import httpx
from hypothesis import given, strategies as st

from app.capture.links import REASON_INVALID_URL, REASON_UNSAFE, check_url
from tests.conftest import FakeResolver

HOST = "example.test"

_BLOCKED_V4 = [
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
]
_BLOCKED_V6 = [
    "::1/128", "::/128", "fc00::/7", "fe80::/10", "ff00::/8", "2001:db8::/32",
]
_PUBLIC_V4 = ["1.0.0.0/16", "8.8.0.0/16", "93.184.216.0/24", "151.101.0.0/16", "185.199.108.0/22"]
_PUBLIC_V6 = ["2606:4700::/32", "2a00:1450::/32", "2620:0:860::/48"]


def _in_net(net: str):
    n = ipaddress.ip_network(net)
    make = ipaddress.IPv4Address if n.version == 4 else ipaddress.IPv6Address
    return st.integers(int(n.network_address), int(n.broadcast_address)).map(make)


def _from_nets(nets: list[str]):
    return st.sampled_from(nets).flatmap(_in_net)


_blocked_v4 = _from_nets(_BLOCKED_V4)
_public_v4 = _from_nets(_PUBLIC_V4)


def _mapped(v4: st.SearchStrategy) -> st.SearchStrategy:
    return v4.map(lambda a: ipaddress.IPv6Address(f"::ffff:{a}"))


def _nat64(v4: st.SearchStrategy) -> st.SearchStrategy:
    return v4.map(lambda a: ipaddress.IPv6Address((0x64FF9B << 96) | int(a)))


# st_ip: blocked addresses (including IPv4-mapped and NAT64 forms) and public ones.
st_blocked_ip = st.one_of(
    _blocked_v4,
    _from_nets(_BLOCKED_V6),
    _mapped(_blocked_v4),
    _nat64(_blocked_v4),
)
st_public_ip = st.one_of(_public_v4, _from_nets(_PUBLIC_V6), _mapped(_public_v4))
st_ip = st.one_of(st_blocked_ip, st_public_ip)


def _check(url: str, answers: list[str]):
    resolver = FakeResolver({HOST: answers})
    return asyncio.run(check_url(url, resolver)), resolver


# Feature: daily-capture-routines-natural-ask, Property 7: The URL guard accepts only public http and https targets
# **Validates: Requirements 4.5, 4.6**
@given(
    public=st.lists(st_public_ip, max_size=3),
    blocked=st_blocked_ip,
    scheme=st.sampled_from(["http", "https"]),
    data=st.data(),
)
def test_any_blocked_address_rejects_the_url(public, blocked, scheme, data):
    answers = [str(ip) for ip in public]
    answers.insert(data.draw(st.integers(0, len(answers))), str(blocked))
    verdict, _ = _check(f"{scheme}://{HOST}/page", answers)
    assert not verdict.ok
    assert verdict.reason == REASON_UNSAFE


# Feature: daily-capture-routines-natural-ask, Property 7: The URL guard accepts only public http and https targets
# **Validates: Requirements 4.5, 4.6**
@given(
    ips=st.lists(st_public_ip, min_size=1, max_size=4),
    scheme=st.sampled_from(["http", "https"]),
    port=st.sampled_from([None, 80, 443]),
)
def test_all_public_addresses_accept_the_url(ips, scheme, port):
    suffix = "" if port is None else f":{port}"
    verdict, resolver = _check(f"{scheme}://{HOST}{suffix}/a?b=1", [str(ip) for ip in ips])
    assert verdict.ok
    assert verdict.host == HOST
    assert verdict.scheme == scheme
    assert verdict.port == (port or (443 if scheme == "https" else 80))
    assert verdict.ips == tuple(str(ip) for ip in ips)
    assert resolver.calls == [(HOST, verdict.port)]


# Feature: daily-capture-routines-natural-ask, Property 7: The URL guard accepts only public http and https targets
# **Validates: Requirements 4.5, 4.6**
@given(ip=st_ip)
def test_literal_ip_hosts_follow_the_same_rule(ip):
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    resolver = FakeResolver({str(ip): [str(ip)]})
    verdict = asyncio.run(check_url(f"https://{host}/", resolver))
    from app.capture.links import is_public_ip

    if verdict.ok:
        assert is_public_ip(ip)
    else:
        assert verdict.reason in (REASON_UNSAFE, "network")


# Feature: daily-capture-routines-natural-ask, Property 7: The URL guard accepts only public http and https targets
# **Validates: Requirements 4.5, 4.6**
@given(
    ips=st.lists(st_public_ip, min_size=1, max_size=2),
    scheme=st.sampled_from(["ftp", "file", "gopher", "ws", "javascript", "data", "ssh"]),
)
def test_other_schemes_are_rejected(ips, scheme):
    verdict, resolver = _check(f"{scheme}://{HOST}/x", [str(ip) for ip in ips])
    assert not verdict.ok
    assert verdict.reason == REASON_INVALID_URL
    assert resolver.calls == []


# Feature: daily-capture-routines-natural-ask, Property 7: The URL guard accepts only public http and https targets
# **Validates: Requirements 4.5, 4.6**
@given(
    ips=st.lists(st_public_ip, min_size=1, max_size=2),
    scheme=st.sampled_from(["http", "https"]),
    port=st.integers(1, 65535).filter(lambda p: p not in (80, 443)),
)
def test_other_ports_are_rejected(ips, scheme, port):
    verdict, resolver = _check(f"{scheme}://{HOST}:{port}/x", [str(ip) for ip in ips])
    assert not verdict.ok
    assert verdict.reason == REASON_INVALID_URL
    assert resolver.calls == []


# Feature: daily-capture-routines-natural-ask, Property 7: The URL guard accepts only public http and https targets
# **Validates: Requirements 4.5, 4.6**
@given(
    ips=st.lists(st_public_ip, min_size=1, max_size=2),
    scheme=st.sampled_from(["http", "https"]),
    user=st.text("abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=8),
    password=st.one_of(st.just(""), st.text("abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=8)),
)
def test_userinfo_is_rejected(ips, scheme, user, password):
    userinfo = f"{user}:{password}" if password else user
    verdict, resolver = _check(f"{scheme}://{userinfo}@{HOST}/x", [str(ip) for ip in ips])
    assert not verdict.ok
    assert verdict.reason == REASON_INVALID_URL
    assert resolver.calls == []


# ---------------------------------------------------------------- Property 8: safe fetching

from app.capture.links import (  # noqa: E402
    ALLOWED_CONTENT_TYPES,
    REASON_CONTENT_TYPE,
    REASON_REDIRECTS,
    LinkError,
    LinkReader,
)
from tests.conftest import make_mock_transport  # noqa: E402

_MAX_REDIRECTS = 5


@st.composite
def st_redirect_chain(draw):
    """A chain of hops. Each entry says whether that hop's host resolves to a blocked address."""
    flags = draw(st.lists(st.sampled_from([False] * 4 + [True]), min_size=1, max_size=8))
    blocked = draw(st_blocked_ip)
    public = draw(st_public_ip)
    return flags, str(blocked), str(public)


def _hop_host(i: int) -> str:
    return f"hop{i}.test"


# Feature: daily-capture-routines-natural-ask, Property 8: Fetching never reaches an unsafe hop and never exceeds its limits
# **Validates: Requirements 4.7, 4.8**
@given(chain=st_redirect_chain())
def test_redirect_chain_never_reaches_unsafe_hop_or_exceeds_limit(chain):
    flags, blocked_ip, public_ip = chain
    last = len(flags) - 1
    resolver = FakeResolver(
        {_hop_host(i): [blocked_ip if bad else public_ip] for i, bad in enumerate(flags)}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        i = int(host[len("hop") : -len(".test")])
        if i < last:
            return httpx.Response(302, headers={"location": f"http://{_hop_host(i + 1)}/"})
        return httpx.Response(200, content=b"ok", headers={"content-type": "text/html"})

    rec = make_mock_transport(handler)
    reader = LinkReader(resolver, transport=rec.transport, max_bytes=1000)

    async def run():
        return await reader.fetch(f"http://{_hop_host(0)}/")

    first_bad = next((i for i, bad in enumerate(flags) if bad), None)
    too_long = last > _MAX_REDIRECTS
    reached = {r.headers["host"] for r in rec.requests}

    try:
        result = asyncio.run(run())
    except LinkError as exc:
        reached = {r.headers["host"] for r in rec.requests}
        assert first_bad is not None or too_long
        if first_bad is not None and first_bad <= _MAX_REDIRECTS:
            assert exc.reason == REASON_UNSAFE
        else:
            assert exc.reason == REASON_REDIRECTS
    else:
        reached = {r.headers["host"] for r in rec.requests}
        assert first_bad is None and not too_long
        assert result.final_url == f"http://{_hop_host(last)}/"

    for i, bad in enumerate(flags):
        if bad:
            assert _hop_host(i) not in reached
    assert len(rec.requests) <= _MAX_REDIRECTS + 1


# Feature: daily-capture-routines-natural-ask, Property 8: Fetching never reaches an unsafe hop and never exceeds its limits
# **Validates: Requirements 4.7, 4.8**
@given(
    body=st.binary(max_size=300),
    cap=st.integers(1, 300),
    ip=st_public_ip,
    mime=st.sampled_from(ALLOWED_CONTENT_TYPES),
)
def test_body_never_exceeds_cap_and_truncated_flag_is_exact(body, cap, ip, mime):
    resolver = FakeResolver({HOST: [str(ip)]})
    rec = make_mock_transport(content=body, headers={"content-type": f"{mime}; charset=utf-8"})
    reader = LinkReader(resolver, transport=rec.transport, max_bytes=cap)
    result = asyncio.run(reader.fetch(f"https://{HOST}/p"))
    assert len(result.body) <= cap
    assert result.body == body[:cap]
    assert result.truncated == (len(body) > cap)


# Feature: daily-capture-routines-natural-ask, Property 8: Fetching never reaches an unsafe hop and never exceeds its limits
# **Validates: Requirements 4.7, 4.8**
@given(
    ip=st_public_ip,
    mime=st.sampled_from(
        ["application/json", "application/pdf", "image/png", "video/mp4",
         "application/octet-stream", "text/css", "text/xml", ""]
    ),
)
def test_disallowed_content_type_is_rejected(ip, mime):
    resolver = FakeResolver({HOST: [str(ip)]})
    headers = {"content-type": mime} if mime else {}
    rec = make_mock_transport(content=b"data", headers=headers)
    reader = LinkReader(resolver, transport=rec.transport, max_bytes=100)
    try:
        asyncio.run(reader.fetch(f"https://{HOST}/p"))
    except LinkError as exc:
        assert exc.reason == REASON_CONTENT_TYPE
    else:
        raise AssertionError("content type should have been rejected")
