"""Safe link reading: URL guard, pinned fetch with manual redirects, HTML parsing.

No Telegram or database imports. DNS and HTTP transport are injectable.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from app.capture.cleaning import excerpt, normalize_text, one_line

ALLOWED_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
ALLOWED_PORTS = (80, 443)
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_BLOCKED_STATUSES = (401, 403, 407, 429, 451)
MIN_TEXT_CHARS = 200
_TITLE_MAX = 200
_DESCRIPTION_MAX = 500

# Reasons carried by LinkError and UrlVerdict.
REASON_INVALID_URL = "invalid_url"
REASON_UNSAFE = "unsafe_address"
REASON_TIMEOUT = "timeout"
REASON_CONTENT_TYPE = "content_type"
REASON_BLOCKED = "blocked"
REASON_REDIRECTS = "too_many_redirects"
REASON_HTTP = "http_error"
REASON_NETWORK = "network"

_BLOCKED_V4 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "240.0.0.0/4",
    )
)
_BLOCKED_V6 = tuple(
    ipaddress.ip_network(n)
    for n in ("fc00::/7", "fe80::/10", "2001:db8::/32", "100::/64", "::/128", "::1/128")
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class LinkError(Exception):
    """Fetch failed. `reason` is one of the REASON_* codes."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class UrlVerdict:
    ok: bool
    host: str = ""
    ips: tuple[str, ...] = ()
    port: int = 0
    scheme: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class FetchResult:
    final_url: str
    content_type: str
    body: bytes
    truncated: bool


@dataclass(frozen=True, slots=True)
class PageContent:
    title: str
    description: str
    text: str
    looks_js_only: bool


class Resolver(Protocol):
    async def resolve(self, host: str, port: int) -> list[str]: ...


class SystemResolver:
    """Resolves with getaddrinfo, so odd spellings like 2130706433 are decoded by the OS."""

    async def resolve(self, host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        seen: list[str] = []
        for info in infos:
            addr = info[4][0]
            if addr not in seen:
                seen.append(addr)
        return seen


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
    if ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_link_local:
        return False
    if ip.is_private or ip.is_reserved:
        return False
    blocked = _BLOCKED_V4 if isinstance(ip, ipaddress.IPv4Address) else _BLOCKED_V6
    if any(ip in net for net in blocked):
        return False
    return bool(ip.is_global)


_BAD_CHARS = re.compile(r"[\s\x00-\x1f\x7f\\]")


def _reject(reason: str) -> UrlVerdict:
    return UrlVerdict(ok=False, reason=reason)


async def check_url(url: str, resolver: Resolver) -> UrlVerdict:
    if not isinstance(url, str) or not url or _BAD_CHARS.search(url):
        return _reject(REASON_INVALID_URL)
    try:
        parts = urlsplit(url)
        port_value = parts.port
        host = parts.hostname
    except ValueError:
        return _reject(REASON_INVALID_URL)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return _reject(REASON_INVALID_URL)
    if not host or "@" in parts.netloc:
        return _reject(REASON_INVALID_URL)
    port = port_value if port_value is not None else (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        return _reject(REASON_INVALID_URL)
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except UnicodeError:
        return _reject(REASON_INVALID_URL)
    if not host_ascii:
        return _reject(REASON_INVALID_URL)
    try:
        raw_ips = await resolver.resolve(host_ascii, port)
    except OSError:
        return _reject(REASON_NETWORK)
    if not raw_ips:
        return _reject(REASON_NETWORK)
    ips: list[str] = []
    for raw in raw_ips:
        try:
            ip = ipaddress.ip_address(str(raw).split("%", 1)[0])
        except ValueError:
            return _reject(REASON_UNSAFE)
        if not is_public_ip(ip):
            return _reject(REASON_UNSAFE)
        ips.append(str(ip))
    return UrlVerdict(ok=True, host=host_ascii, ips=tuple(ips), port=port, scheme=scheme)


def _pinned_url(parts, verdict: UrlVerdict, ip: str) -> str:
    literal = f"[{ip}]" if ":" in ip else ip
    default = 443 if verdict.scheme == "https" else 80
    netloc = literal if verdict.port == default else f"{literal}:{verdict.port}"
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{verdict.scheme}://{netloc}{path}{query}"


def _host_header(verdict: UrlVerdict) -> str:
    default = 443 if verdict.scheme == "https" else 80
    host = f"[{verdict.host}]" if ":" in verdict.host else verdict.host
    return host if verdict.port == default else f"{host}:{verdict.port}"


class LinkReader:
    def __init__(
        self,
        resolver: Resolver,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_bytes: int,
        total_timeout: float = 15.0,
        max_redirects: int = 5,
    ) -> None:
        self._resolver = resolver
        self._transport = transport
        self._max_bytes = max_bytes
        self._total_timeout = total_timeout
        self._max_redirects = max_redirects

    async def fetch(self, url: str) -> FetchResult:
        try:
            async with asyncio.timeout(self._total_timeout):
                return await self._fetch(url)
        except TimeoutError:
            raise LinkError(REASON_TIMEOUT) from None

    async def _fetch(self, url: str) -> FetchResult:
        client_kwargs: dict = {
            "trust_env": False,
            "follow_redirects": False,
            "timeout": httpx.Timeout(self._total_timeout),
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            current = url
            for _hop in range(self._max_redirects + 1):
                verdict = await check_url(current, self._resolver)
                if not verdict.ok:
                    raise LinkError(verdict.reason)
                response_info = await self._request(client, current, verdict)
                if isinstance(response_info, str):
                    current = response_info
                    continue
                return response_info
        raise LinkError(REASON_REDIRECTS)

    async def _request(
        self, client: httpx.AsyncClient, url: str, verdict: UrlVerdict
    ) -> FetchResult | str:
        """Fetch one hop. Returns a FetchResult, or the absolute redirect target."""
        parts = urlsplit(url)
        headers = {
            "Host": _host_header(verdict),
            "User-Agent": "Mozilla/5.0 (compatible; SecondBrainBot/1.0)",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
        }
        extensions = {"sni_hostname": verdict.host} if verdict.scheme == "https" else {}
        last_error: Exception | None = None
        for ip in verdict.ips:
            target = _pinned_url(parts, verdict, ip)
            try:
                async with client.stream(
                    "GET", target, headers=headers, extensions=extensions
                ) as resp:
                    return await self._handle(resp, url)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_error = exc
                continue
            except httpx.TimeoutException:
                raise LinkError(REASON_TIMEOUT) from None
            except httpx.HTTPError:
                raise LinkError(REASON_NETWORK) from None
        if isinstance(last_error, httpx.ConnectTimeout):
            raise LinkError(REASON_TIMEOUT)
        raise LinkError(REASON_NETWORK)

    async def _handle(self, resp: httpx.Response, url: str) -> FetchResult | str:
        status = resp.status_code
        if status in _REDIRECT_STATUSES:
            location = resp.headers.get("location")
            if not location:
                raise LinkError(REASON_HTTP)
            return urljoin(url, location.strip())
        if status in _BLOCKED_STATUSES:
            raise LinkError(REASON_BLOCKED)
        if status >= 400 or status < 200:
            raise LinkError(REASON_HTTP)
        raw_type = resp.headers.get("content-type", "")
        mime = raw_type.split(";", 1)[0].strip().lower()
        if mime not in ALLOWED_CONTENT_TYPES:
            raise LinkError(REASON_CONTENT_TYPE)
        buf = bytearray()
        truncated = False
        async for chunk in resp.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > self._max_bytes:
                truncated = True
                del buf[self._max_bytes :]
                break
        return FetchResult(final_url=url, content_type=raw_type, body=bytes(buf), truncated=truncated)


# ---------------------------------------------------------------- HTML parsing

_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "svg", "template", "nav", "header", "footer", "aside", "form"}
)
_MAIN_TAGS = frozenset({"article", "main"})
_BLOCK_TAGS = frozenset(
    {
        "p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article", "main",
        "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "hr", "dd", "dt", "figure",
        "figcaption", "td", "th",
    }
)


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.main_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.og_title = ""
        self.meta_desc = ""
        self.og_desc = ""
        self.all_parts: list[str] = []
        self.main_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            name = (a.get("name") or a.get("property") or "").lower()
            content = a.get("content", "")
            if name == "description" and not self.meta_desc:
                self.meta_desc = content
            elif name == "og:description" and not self.og_desc:
                self.og_desc = content
            elif name == "og:title" and not self.og_title:
                self.og_title = content
            return
        if tag == "title":
            self.in_title = True
            return
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
            return
        if tag in _MAIN_TAGS and self.skip_depth == 0:
            self.main_depth += 1
        if tag in _BLOCK_TAGS:
            self._add("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS or tag in _MAIN_TAGS or tag == "title":
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
            return
        if tag in _SKIP_TAGS:
            if self.skip_depth > 0:
                self.skip_depth -= 1
            return
        if tag in _MAIN_TAGS and self.skip_depth == 0 and self.main_depth > 0:
            self.main_depth -= 1
        if tag in _BLOCK_TAGS:
            self._add("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.skip_depth:
            return
        self._add(data)

    def _add(self, s: str) -> None:
        if self.skip_depth:
            return
        self.all_parts.append(s)
        if self.main_depth:
            self.main_parts.append(s)


def _charset(content_type: str, body: bytes) -> str:
    m = re.search(r"charset\s*=\s*[\"']?([\w.\-:]+)", content_type, re.IGNORECASE)
    if not m:
        m = re.search(rb"<meta[^>]+charset\s*=\s*[\"']?([\w.\-:]+)", body[:4096], re.IGNORECASE)
        name = m.group(1).decode("ascii", "ignore") if m else ""
    else:
        name = m.group(1)
    return name or "utf-8"


def _decode(body: bytes, content_type: str) -> str:
    for enc in (_charset(content_type, body), "utf-8"):
        try:
            return body.decode(enc, errors="replace")
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace")


def parse_html(body: bytes, content_type: str, max_chars: int) -> PageContent:
    decoded = _decode(body, content_type)
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime == "text/plain":
        full = normalize_text(decoded)
        return PageContent("", "", excerpt(full, max_chars), len(full) < MIN_TEXT_CHARS)
    parser = _PageParser()
    try:
        parser.feed(decoded)
        parser.close()
    except Exception:  # html.parser is lenient; never let a odd page crash capture
        pass
    main_text = normalize_text("".join(parser.main_parts))
    full = main_text or normalize_text("".join(parser.all_parts))
    title = one_line("".join(parser.title_parts), _TITLE_MAX) or one_line(
        parser.og_title, _TITLE_MAX
    )
    description = one_line(parser.meta_desc, _DESCRIPTION_MAX) or one_line(
        parser.og_desc, _DESCRIPTION_MAX
    )
    return PageContent(
        title=title,
        description=description,
        text=excerpt(full, max_chars),
        looks_js_only=len(full) < MIN_TEXT_CHARS,
    )


def fetch_status(page: PageContent) -> str:
    """ok at 200+ characters of text, partial with a title or description, else failed."""
    if len(page.text) >= MIN_TEXT_CHARS:
        return "ok"
    if page.title or page.description:
        return "partial"
    return "failed"
