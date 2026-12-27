"""Smoke test visual untuk halaman OAuth (bukan bagian pytest).

Menjalankan gateway sungguhan di 127.0.0.1 (uvicorn di thread), dengan upstream tiruan dan
fetcher CIMD/logo tiruan (sandbox tidak bisa memakai chatgpt.com), lalu memakai Chromium lewat
Playwright untuk:

* membuka login, consent (CIMD ala ChatGPT dan DCR), dan halaman error pada 1280x800 dan 390x844,
* memastikan semua sub-resource berasal dari origin gateway (tanpa domain eksternal),
* memastikan tidak ada pesan konsol berupa pelanggaran CSP,
* menekan Izinkan dan Tolak lalu memeriksa redirect (tujuan dicegat, tidak keluar jaringan),
* menyimpan dua screenshot (login dan consent) ke docs/images/ di root repositori.

Playwright sengaja tidak masuk requirements*.txt. Pasang hanya di venv lokal:

    .venv/bin/pip install playwright
    .venv/bin/playwright install chromium     # tambahkan --with-deps di Debian/Ubuntu
    .venv/bin/python tools/smoke_pages.py

Di distro yang tidak resmi didukung Playwright, binary node-nya bisa butuh libatomic.so.1
(taruh di LD_LIBRARY_PATH). Skrip keluar dengan kode 1 bila ada pemeriksaan yang gagal.
"""
from __future__ import annotations

import json
import socket
import struct
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.app import create_app  # noqa: E402
from gateway.config import Settings  # noqa: E402
from gateway.hashpw import hash_password  # noqa: E402
from gateway.oauth.pkce import challenge_for  # noqa: E402
from tests.upstream_mock import StreamingASGITransport, UpstreamMock  # noqa: E402

PASSWORD = "correct horse battery staple"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
CIMD_URL = "https://chatgpt.com/oauth/client.json"
VIEWPORTS = {"desktop": {"width": 1280, "height": 800}, "phone": {"width": 390, "height": 844}}
OUT = ROOT.parent.parent / "docs" / "images"
# Only these screenshots are kept for the documentation (synthetic data, no real client).
KEEP = {("login", "desktop"): "gateway-login.png", ("consent-dcr", "desktop"): "gateway-consent.png"}
FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        FAILURES.append(label)


def make_png(size: int = 64) -> bytes:
    """PNG RGB kecil (gradien lavender) tanpa Pillow."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(
        b"\x00" + b"".join(bytes((120 + x * 2 % 100, 100 + y * 2 % 100, 230)) for x in range(size))
        for y in range(size)
    )
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_gateway(port: int, state_dir: str) -> tuple[uvicorn.Server, str]:
    base = f"http://127.0.0.1:{port}"
    cimd_doc = json.loads((ROOT / "tests/fixtures/chatgpt_client.json").read_bytes())
    png = make_png()

    async def cimd(url: str, max_bytes: int) -> bytes:
        return json.dumps(cimd_doc).encode()

    async def logos(url: str, max_bytes: int) -> bytes:
        return png

    env = {"PUBLIC_BASE_URL": base, "OWNER_PASSWORD_HASH": hash_password(PASSWORD, n=2**4),
           "SESSION_SECRET": "s" * 40, "UPSTREAM_API_KEY": "upstream-secret-key-value", "STATE_DIR": state_dir, "LOG_LEVEL": "WARNING"}
    upstream = httpx.AsyncClient(transport=StreamingASGITransport(UpstreamMock()), base_url="http://upstream")
    app = create_app(Settings.from_env(env), cimd_fetcher=cimd, logo_fetcher=logos, upstream_client=upstream)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server, base
        time.sleep(0.1)
    raise SystemExit("gateway tidak mau start")


def register_dcr(base: str) -> str:
    r = httpx.post(base + "/register", json={"redirect_uris": [REDIRECT], "client_name": "Example MCP Client"})
    r.raise_for_status()
    return r.json()["client_id"]


def auth_url(base: str, client_id: str, state: str = "st-1") -> str:
    params = {"client_id": client_id, "redirect_uri": REDIRECT, "response_type": "code",
              "code_challenge": challenge_for("v" * 50), "code_challenge_method": "S256",
              "state": state, "resource": f"{base}/mcp", "scope": "mcp"}
    return base + "/authorize?" + urlencode(params)


class Watcher:
    """Mengumpulkan konsol dan request satu halaman."""

    def __init__(self, page, base: str) -> None:
        self.base, self.console, self.external, self.redirects = base, [], [], []
        page.on("console", lambda m: self.console.append(f"{m.type}: {m.text}"))
        page.on("pageerror", lambda e: self.console.append(f"pageerror: {e}"))
        page.on("request", self._request)

    def _request(self, req) -> None:
        if req.url.startswith(self.base) or req.url.startswith("data:"):
            return
        if req.is_navigation_request() and req.url.startswith(REDIRECT):
            self.redirects.append(req.url)
        else:
            self.external.append(f"{req.resource_type} {req.url}")


def new_page(browser, viewport: dict, base: str):
    ctx = browser.new_context(viewport=viewport)
    page = ctx.new_page()
    # Tujuan redirect dicegat: tidak ada trafik ke chatgpt.com.
    page.route(REDIRECT + "*", lambda route: route.fulfill(status=200, content_type="text/plain", body="redirect diterima"))
    return ctx, page, Watcher(page, base)


def shot(page, name: str, device: str) -> None:
    page.wait_for_load_state("networkidle")
    if (name, device) in KEEP:
        OUT.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT / KEEP[(name, device)]), full_page=True)


def to_consent(page, base: str, client_id: str) -> None:
    page.goto(auth_url(base, client_id))
    page.fill("input[name=password]", PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_selector("button[value=approve]")


def audit(w: Watcher, label: str) -> None:
    csp = [m for m in w.console if "content security policy" in m.lower() or "refused to" in m.lower()]
    check(not csp, f"{label}: tanpa pelanggaran CSP")
    if w.console:
        print("     konsol:", w.console)
    check(not w.external, f"{label}: tanpa request eksternal {w.external[:3]}")


def pages_for(browser, base: str, device: str, viewport: dict, dcr_id: str) -> None:
    ctx, page, w = new_page(browser, viewport, base)
    page.goto(auth_url(base, CIMD_URL))
    shot(page, "login", device)
    page.fill("input[name=password]", "salah")
    page.click("button[type=submit]")
    page.wait_for_selector(".alert")
    shot(page, "login-error", device)
    page.fill("input[name=password]", PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_selector("button[value=approve]")
    shot(page, "consent-cimd", device)
    check(page.evaluate("document.querySelector('.avatar img').naturalWidth") > 0, f"{device}: logo CIMD tampil lewat proxy")
    audit(w, f"{device} login+consent CIMD")
    ctx.close()

    ctx, page, w = new_page(browser, viewport, base)
    to_consent(page, base, dcr_id)
    shot(page, "consent-dcr", device)
    audit(w, f"{device} consent DCR")
    ctx.close()

    ctx, page, w = new_page(browser, viewport, base)
    page.goto(base + "/authorize?client_id=tidak-ada&redirect_uri=https://x.example/cb&response_type=code")
    shot(page, "error", device)
    audit(w, f"{device} halaman error")
    ctx.close()


def decisions(browser, base: str, client_id: str, label: str) -> None:
    for action, expect in (("approve", "code"), ("deny", "error")):
        ctx, page, w = new_page(browser, VIEWPORTS["desktop"], base)
        to_consent(page, base, client_id)
        with page.expect_navigation():
            page.click(f"button[value={action}]")
        page.wait_for_load_state("networkidle")
        query = parse_qs(urlsplit(page.url).query)
        ok = page.url.startswith(REDIRECT) and expect in query and query.get("state") == ["st-1"] and query.get("iss") == [base]
        check(ok, f"{label}: {action} mengalihkan ke redirect dengan {expect}, state, iss")
        if action == "deny":
            check(query.get("error") == ["access_denied"], f"{label}: deny memberi access_denied")
        check(not [m for m in w.console if "content security policy" in m.lower()], f"{label}: {action} tanpa pelanggaran CSP")
        ctx.close()


def main() -> int:
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as state:
        server, base = start_gateway(free_port(), state)
        try:
            dcr_id = register_dcr(base)
            with sync_playwright() as p:
                browser = p.chromium.launch()
                print("browser:", browser.version)
                for device, viewport in VIEWPORTS.items():
                    pages_for(browser, base, device, viewport, dcr_id)
                decisions(browser, base, CIMD_URL, "CIMD")
                decisions(browser, base, register_dcr(base), "DCR")
                browser.close()
        finally:
            server.should_exit = True
    print("HASIL:", "GAGAL" if FAILURES else "LULUS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
