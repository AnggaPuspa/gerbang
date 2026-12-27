"""Preview HTTP routes: token auth, Range, headers, file policy, Bearer exemption scope."""

from __future__ import annotations

from app.i18n import t

import asyncio
import logging
import os
import tracemalloc
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.preview.files import SUPPORTED_EXTENSIONS
from app.preview.routes import STATIC_ROOT, content_disposition, parse_range
from tests.conftest import TOKEN
from tests.helpers import write

DATA = bytes(range(256)) * 40  # 10240 bytes


@pytest.fixture
def app(settings: Settings, drive_root: Path):
    write(drive_root, "files/data.pdf", b"%PDF-1.4\n" + DATA)
    write(drive_root, "files/other.pdf", b"%PDF-1.4 other")
    write(drive_root, "files/note.md", "# hai\n")
    write(drive_root, "files/pic.svg", '<svg xmlns="http://www.w3.org/2000/svg"/>')
    write(drive_root, "files/naïve \"q\".txt", "isi")
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def link(app, path: str, ttl: int = 600) -> str:
    """Token for ``path`` (signed directly so tests control the TTL)."""
    svc = app.app.state.preview
    token, _ = svc.signer.sign(path, ttl, svc.clock())
    return token


def raw(client, app, path="files/data.pdf", **kw):
    return client.get(f"/p/{link(app, path)}/raw", **kw)


# -- full responses and headers ----------------------------------------------------------


def test_raw_full_no_auth_and_headers(client, app) -> None:
    r = raw(client, app)
    assert r.status_code == 200
    assert r.content == b"%PDF-1.4\n" + DATA
    h = r.headers
    assert h["content-type"] == "application/pdf"
    assert h["content-length"] == str(len(r.content))
    assert h["accept-ranges"] == "bytes"
    assert h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "private, no-store"
    assert h["referrer-policy"] == "no-referrer"
    assert h["cross-origin-resource-policy"] == "same-origin"
    assert h["content-security-policy"] == "sandbox; default-src 'none'"
    assert h["content-disposition"] == 'inline; filename="data.pdf"; filename*=UTF-8\'\'data.pdf'


def test_download_flag_and_unicode_filename(client, app) -> None:
    r = raw(client, app, 'files/naïve "q".txt', params={"download": "1"})
    cd = r.headers["content-disposition"]
    assert cd.startswith('attachment; filename="na_ve _q_.txt"')
    assert "filename*=UTF-8''na%C3%AFve%20%22q%22.txt" in cd
    assert r.headers["content-type"] == "text/plain; charset=utf-8"
    assert content_disposition("a\r\nb.txt", False).count("\n") == 0


def test_svg_headers_keep_sandbox(client, app) -> None:
    r = raw(client, app, "files/pic.svg")
    assert r.headers["content-type"] == "image/svg+xml"
    csp = r.headers["content-security-policy"]
    assert csp.startswith("sandbox;") and "script" not in csp


def test_head_has_no_body_but_correct_length(client, app) -> None:
    r = client.head(f"/p/{link(app, 'files/data.pdf')}/raw")
    assert r.status_code == 200 and r.content == b""
    assert r.headers["content-length"] == str(len(DATA) + 9)
    assert r.headers["accept-ranges"] == "bytes"


# -- Range matrix ---------------------------------------------------------------------------

FULL = b"%PDF-1.4\n" + DATA
N = len(FULL)


@pytest.mark.parametrize(
    ("header", "start", "end"),
    [
        ("bytes=0-99", 0, 99),
        ("bytes=100-199", 100, 199),
        ("bytes=-50", N - 50, N - 1),
        ("bytes=10000-", 10000, N - 1),
        (f"bytes={N - 5}-{N + 500}", N - 5, N - 1),
        ("bytes=0-0", 0, 0),
        (f"bytes=-{N + 100}", 0, N - 1),
        ("BYTES=5-9", 5, 9),
    ],
)
def test_range_206(client, app, header, start, end) -> None:
    r = raw(client, app, headers={"Range": header})
    assert r.status_code == 206
    assert r.content == FULL[start : end + 1]
    assert r.headers["content-range"] == f"bytes {start}-{end}/{N}"
    assert r.headers["content-length"] == str(end - start + 1)
    assert r.headers["content-type"] == "application/pdf"


@pytest.mark.parametrize("header", [f"bytes={N}-", f"bytes={N + 10}-{N + 20}", "bytes=-0"])
def test_range_416(client, app, header) -> None:
    r = raw(client, app, headers={"Range": header})
    assert r.status_code == 416
    assert r.headers["content-range"] == f"bytes */{N}"
    assert r.content == b""


@pytest.mark.parametrize(
    "header", ["bytes=abc", "bytes=5-2", "bytes=", "bytes=-", "items=0-5", "0-5", "bytes=0-5,10-20",
               "bytes=1-2-3", "bytes=" + "9" * 40 + "-"],
)
def test_range_ignored_gives_full_200(client, app, header) -> None:
    r = raw(client, app, headers={"Range": header})
    assert r.status_code == 200 and r.content == FULL
    assert "content-range" not in r.headers


def test_head_with_range(client, app) -> None:
    r = client.head(f"/p/{link(app, 'files/data.pdf')}/raw", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == b"" and r.headers["content-length"] == "10"


def test_if_range(client, app) -> None:
    first = raw(client, app)
    etag, lm = first.headers["etag"], first.headers["last-modified"]
    for validator in (etag, lm):
        r = raw(client, app, headers={"Range": "bytes=0-9", "If-Range": validator})
        assert r.status_code == 206
    for validator in ('"nope"', "Mon, 01 Jan 2001 00:00:00 GMT", "W/" + etag):
        r = raw(client, app, headers={"Range": "bytes=0-9", "If-Range": validator})
        assert r.status_code == 200 and r.content == FULL


def test_parse_range_empty_file() -> None:
    assert parse_range("bytes=0-0", 0)[0] == "unsatisfiable"
    assert parse_range("bytes=-5", 0)[0] == "unsatisfiable"
    assert parse_range(None, 0)[0] == "full"


# -- token errors ---------------------------------------------------------------------------


def test_expired_token_exact_message_no_leak(client, app, drive_root) -> None:
    token = link(app, "files/data.pdf", ttl=1)
    app.app.state.preview.clock = lambda: 4_000_000_000.0
    for suffix in ("/raw", ""):
        r = client.get(f"/p/{token}{suffix}")
        assert r.status_code == 401
        assert t("preview.expired") in r.text
        assert "data.pdf" not in r.text and str(drive_root) not in r.text
    assert t("preview.expired") == "Link pratinjau sudah kedaluwarsa. Minta ulang di chat Telegram."
    assert client.get(f"/p/{token}/raw").text == t("preview.expired")


def test_tampered_and_garbage_tokens_401(client, app) -> None:
    token = link(app, "files/data.pdf")
    for bad in (token[:-3] + "AAA", "garbage", "a.b", "x" * 9000):
        for suffix in ("/raw", ""):
            r = client.get(f"/p/{bad}{suffix}")
            assert r.status_code == 401 and t("preview.expired") in r.text


def test_token_for_a_cannot_read_b(client, app) -> None:
    r = raw(client, app, "files/other.pdf")
    assert r.content == b"%PDF-1.4 other"
    assert r.content != FULL


def test_deleted_file_404(client, app, drive_root) -> None:
    token = link(app, "files/other.pdf")
    (drive_root / "files/other.pdf").unlink()
    r = client.get(f"/p/{token}/raw")
    assert r.status_code == 404 and "other.pdf" not in r.text
    assert client.get(f"/p/{token}").status_code == 404


# -- file policy at request time ------------------------------------------------------------


@pytest.fixture
def evil(drive_root: Path, tmp_path: Path) -> Path:
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET-OUTSIDE")
    write(drive_root, "x/real.txt", "real")
    write(drive_root, "courses/_lms/data.json", "{}")
    return outside


def test_symlink_swapped_after_issuance_rejected(client, app, drive_root, evil) -> None:
    token = link(app, "x/real.txt")
    assert client.get(f"/p/{token}/raw").text == "real"
    (drive_root / "x/real.txt").unlink()
    os.symlink(evil, drive_root / "x/real.txt")
    r = client.get(f"/p/{token}/raw")
    assert r.status_code == 403 and "SECRET" not in r.text


def test_symlink_in_directory_component_rejected(client, app, drive_root, evil) -> None:
    link_dir = drive_root / "linkdir"
    os.symlink(evil.parent, link_dir)
    r = client.get(f"/p/{link(app, 'linkdir/outside.txt')}/raw")
    assert r.status_code == 403 and "SECRET" not in r.text


def test_symlink_to_forbidden_file_rejected(client, app, drive_root, evil) -> None:
    os.symlink(drive_root / "courses/_lms/data.json", drive_root / "x/alias.txt")
    assert client.get(f"/p/{link(app, 'x/alias.txt')}/raw").status_code == 403


@pytest.mark.parametrize(
    "path",
    ["files/x.pptx", "files/x.db", "files/x.db-wal", "files/x.exe", "files/noext", "courses/_lms/data.json",
     "courses/_LMS/data.json", "files/.hidden.txt", "files/sub.pdf", "../etc/passwd.txt", ""],  # "" gives an invalid token (401)
)
def test_forbidden_paths_403_or_404_never_200(client, app, drive_root, path) -> None:
    write(drive_root, "files/x.pptx", b"PK")
    write(drive_root, "files/x.db", b"SQLite")
    write(drive_root, "files/x.db-wal", b"w")
    write(drive_root, "files/x.exe", b"MZ")
    write(drive_root, "files/noext", b"x")
    write(drive_root, "files/.hidden.txt", b"x")
    (drive_root / "files/sub.pdf").mkdir(exist_ok=True)
    write(drive_root, "courses/_lms/data.json", "{}")
    r = client.get(f"/p/{link(app, path)}/raw")
    assert r.status_code in (401, 403, 404)


def test_state_db_inside_drive_is_protected(settings, drive_root) -> None:
    app = create_app(replace(settings, state_db=drive_root / "internal" / "state.pdf"))
    with TestClient(app) as c:
        assert (drive_root / "internal" / "state.pdf").exists()
        assert c.get(f"/p/{link(app, 'internal/state.pdf')}/raw").status_code == 403


def test_fifo_rejected_without_hanging(client, app, drive_root) -> None:
    os.mkfifo(drive_root / "files/pipe.txt")
    r = client.get(f"/p/{link(app, 'files/pipe.txt')}/raw")
    assert r.status_code == 403


def test_size_caps(settings, drive_root) -> None:
    write(drive_root, "files/big.pdf", b"%PDF" + b"0" * 5000)
    write(drive_root, "files/big.txt", "x" * 5000)
    app = create_app(replace(settings, preview_max_mb=0.004))  # ~4194 bytes
    with TestClient(app) as c:
        assert c.get(f"/p/{link(app, 'files/big.pdf')}/raw").status_code == 413
        assert c.get(f"/p/{link(app, 'files/big.txt')}/raw").status_code == 413


def test_every_supported_extension_serves(client, app, drive_root) -> None:
    for ext in SUPPORTED_EXTENSIONS:
        write(drive_root, f"all/f{ext}", b"content")
        r = client.get(f"/p/{link(app, f'all/f{ext}')}/raw")
        assert r.status_code == 200 and r.content == b"content", ext
        assert r.headers["content-type"] != "application/octet-stream"
    assert len(SUPPORTED_EXTENSIONS) == 20


# -- viewer and static ------------------------------------------------------------------------


def test_viewer_html_nonce_csp_and_data(client, app, drive_root) -> None:
    token = link(app, "files/data.pdf")
    r = client.get(f"/p/{token}")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    nonce = csp.split("'nonce-")[1].split("'")[0]
    assert f'nonce="{nonce}"' in r.text and "{{NONCE}}" not in r.text and "{{DATA}}" not in r.text
    assert "script-src 'self' 'nonce-" in csp and "https://telegram.org" in csp
    assert "frame-ancestors https://web.telegram.org https://*.telegram.org https://telegram.org" in csp
    assert "base-uri 'none'" in csp and "form-action 'none'" in csp and "default-src 'none'" in csp
    # Scripts stay strict: no inline or eval. Styles allow inline (KaTeX, mermaid, docx-preview).
    script_src = next(d for d in csp.split("; ") if d.startswith("script-src"))
    assert "unsafe-inline" not in script_src
    assert "unsafe-eval" not in script_src.replace("wasm-unsafe-eval", "")
    assert "'wasm-unsafe-eval'" in script_src
    assert "style-src 'self' 'unsafe-inline'" in csp
    assert "unsafe-eval" not in csp.replace("wasm-unsafe-eval", "")
    assert "connect-src 'self'" in csp and "img-src 'self' data: blob:" in csp
    assert "x-frame-options" not in r.headers
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert str(drive_root) not in r.text and "files/data.pdf" not in r.text and "data.pdf" in r.text
    assert TOKEN not in r.text
    nonce2 = client.get(f"/p/{token}").headers["content-security-policy"].split("'nonce-")[1][:10]
    assert nonce2 != nonce[:10]


def test_viewer_escapes_script_breaking_filenames(client, app, drive_root) -> None:
    name = "<img src=x onerror=1>&.txt"
    write(drive_root, f"files/{name}", "x")
    r = client.get(f"/p/{link(app, f'files/{name}')}")
    assert r.status_code == 200
    assert "<img" not in r.text and "\\u003cimg src=x onerror=1\\u003e\\u0026.txt" in r.text


def test_static_assets(client) -> None:
    r = client.get("/p/static/viewer.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/javascript")
    assert r.headers["cache-control"] == "no-cache"  # unversioned path: always revalidate
    assert r.headers["etag"]
    assert r.headers["x-content-type-options"] == "nosniff"
    lib = client.get("/p/static/vendor/marked-18.4.4/marked.umd.js")
    assert lib.status_code == 200
    assert lib.headers["cache-control"] == "public, max-age=31536000, immutable"
    wasm = client.get("/p/static/vendor/pdfjs-dist-6.5.438/wasm/openjpeg.wasm")
    assert wasm.status_code == 200 and wasm.headers["content-type"] == "application/wasm"
    font = client.get("/p/static/vendor/katex-0.19.1/fonts/KaTeX_Main-Regular.woff2")
    assert font.status_code == 200 and font.headers["content-type"] == "font/woff2"
    assert client.head("/p/static/viewer.js").status_code == 200
    assert client.get("/p/static/viewer.html").status_code == 404  # template is not public


@pytest.mark.parametrize(
    "path",
    ["/p/static/../viewer.html", "/p/static/%2e%2e/viewer.html", "/p/static/..%2fviewer.js",
     "/p/static/%2e%2e%2f%2e%2e%2fconfig.py", "/p/static/..\\viewer.js", "/p/static/a%00.js",
     "/p/static/.hidden.js", "/p/static/", "/p/static", "/p/static//viewer.js", "/p/static/nofile.js",
     "/p/static/viewer.js/", "/p/static/viewer.py"],
)
def test_static_traversal_rejected(client, path) -> None:
    r = client.get(path)
    assert r.status_code in (401, 404), path
    assert "import" not in r.text and "Memuat" not in r.text


def test_static_symlink_rejected(client) -> None:
    link_path = STATIC_ROOT / "evil-link.js"
    try:
        os.symlink(__file__, link_path)
    except OSError:
        pytest.skip("no symlinks")
    try:
        assert client.get("/p/static/evil-link.js").status_code == 404
    finally:
        link_path.unlink()


# -- Bearer exemption scope -------------------------------------------------------------------

MCP_INIT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.mark.parametrize("path", ["/mcp", "/mcp/", "/upload", "/", "/p", "/P/x", "//mcp", "/p/../mcp",
                                  "/p%2f..%2fmcp", "/pp/x", "/p.x", "/preview", "/health/x"])
def test_everything_else_still_needs_bearer(client, path) -> None:
    for method in ("GET", "POST"):
        r = client.request(method, path, headers=MCP_INIT, json={} if method == "POST" else None)
        assert r.status_code == 401, (method, path)
        assert r.json() == {"error": "unauthorized"}


def test_p_paths_never_reach_mcp_even_with_odd_shapes(client) -> None:
    for path in ("/p/", "/p/a/b/c", "/p/x/raw/extra", "/p/x/", "/p%2fx", "/p%2f..%2fmcp"):
        for method in ("GET", "POST", "DELETE"):
            r = client.request(method, path, headers=MCP_INIT, json={} if method == "POST" else None)
            assert r.status_code in (401, 404, 405), (method, path, r.status_code)
            assert "jsonrpc" not in r.text and "result" not in r.text


def test_wrong_method_on_preview_routes_is_405_not_mcp(client, app) -> None:
    token = link(app, "files/data.pdf")
    for suffix in ("", "/raw"):
        r = client.post(f"/p/{token}{suffix}", headers=MCP_INIT, json={})
        assert r.status_code == 405 and "GET" in r.headers["allow"]


def test_existing_routes_unchanged(client) -> None:
    assert client.get("/health").status_code == 200
    r = client.post("/mcp", headers={**MCP_INIT, "Authorization": f"Bearer {TOKEN}"}, json={})
    assert r.status_code != 401


def test_preview_disabled_removes_routes_and_exemption(settings) -> None:
    app = create_app(replace(settings, preview_enabled=False))
    with TestClient(app) as c:
        for path in ("/p/x", "/p/x/raw", "/p/static/viewer.js"):
            assert c.get(path).status_code == 401
        assert c.get("/p/static/viewer.js", headers={"Authorization": f"Bearer {TOKEN}"}).status_code != 200
        assert app.app.state.preview is None


# -- logging ----------------------------------------------------------------------------------


def test_access_log_filter_redacts_token_and_secrets_stay_out_of_logs(client, app, caplog) -> None:
    from app.main import RedactPreviewTokens

    token = link(app, "files/data.pdf")
    rec = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("192.0.2.4:5", "GET", f"/p/{token}/raw?download=1", "1.1", 200), None,
    )
    assert RedactPreviewTokens().filter(rec)
    out = rec.getMessage()
    assert token not in out and "/p/[redacted]/raw?download=1" in out
    rec2 = logging.LogRecord("x", logging.INFO, "", 0, f"GET /p/{token} 200", None, None)
    RedactPreviewTokens().filter(rec2)
    assert token not in rec2.getMessage()
    static = logging.LogRecord("x", logging.INFO, "", 0, "%s", ("/p/static/viewer.js",), None)
    RedactPreviewTokens().filter(static)
    assert static.getMessage() == "/p/static/viewer.js"
    # the filter is installed once, on the real uvicorn logger
    filters = [f for f in logging.getLogger("uvicorn.access").filters if isinstance(f, RedactPreviewTokens)]
    assert len(filters) == 1

    caplog.set_level(logging.DEBUG)
    expired = link(app, "files/data.pdf", ttl=1)
    app.app.state.preview.clock = lambda: 4_000_000_000.0
    bodies = [client.get(f"/p/{expired}/raw").text, client.get(f"/p/{expired}").text]
    bodies.append(client.get(f"/p/{token}x/raw").text)
    text = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))
    )
    for secret in (expired, token, TOKEN):
        assert secret not in text
        assert all(secret not in b for b in bodies)
    assert "preview_raw status=rejected code=invalid_or_expired_token" in text


# -- streaming --------------------------------------------------------------------------------


def _asgi_get(app, path: str, headers: list[tuple[bytes, bytes]]):
    sent: list[dict] = []

    async def run() -> None:
        async def receive():
            await asyncio.sleep(3600)  # the client never disconnects

        async def send(msg):
            if msg["type"] == "http.response.body":  # keep sizes only: bodies must not pile up
                msg = {**msg, "size": len(msg["body"]), "body": b""}
            sent.append(msg)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "headers": headers, "server": ("t", 80), "client": ("c", 1), "root_path": "",
        }
        await app(scope, receive, send)

    asyncio.run(run())
    return sent


def test_large_file_range_streams_in_chunks_with_flat_memory(settings, drive_root) -> None:
    big = drive_root / "files" / "huge.pdf"
    big.parent.mkdir(exist_ok=True)
    size = 64 * 1024 * 1024
    with open(big, "wb") as fh:
        fh.write(b"%PDF-1.7\n")
        fh.truncate(size)  # sparse
    app = create_app(replace(settings, preview_max_mb=200))
    token = link(app, "files/huge.pdf")
    auth = [(b"range", b"bytes=100-" + str(20 * 1024 * 1024).encode())]
    tracemalloc.start()
    sent = _asgi_get(app, f"/p/{token}/raw", auth)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    start = sent[0]
    assert start["status"] == 206
    headers = dict(start["headers"])
    expected = 20 * 1024 * 1024 - 100 + 1
    assert headers[b"content-length"] == str(expected).encode()
    bodies = [m for m in sent if m["type"] == "http.response.body"]
    assert len(bodies) >= expected // (64 * 1024)
    assert all(m["size"] <= 64 * 1024 for m in bodies)
    assert sum(m["size"] for m in bodies) == expected
    assert bodies[-1].get("more_body", False) is False
    assert peak < 4 * 1024 * 1024, peak


def test_fd_closed_after_response_and_on_disconnect(settings, drive_root) -> None:
    write(drive_root, "files/a.pdf", b"%PDF" + b"x" * 300_000)
    app = create_app(settings)
    token = link(app, "files/a.pdf")
    before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    _asgi_get(app, f"/p/{token}/raw", [])
    _asgi_get(app, f"/p/{token}/raw", [(b"range", b"bytes=9999999-")])  # 416 path
    if before is not None:
        assert len(os.listdir("/proc/self/fd")) <= before + 1
    sent: list[dict] = []

    async def run() -> None:
        calls = 0

        async def receive():
            nonlocal calls
            calls += 1
            return {"type": "http.disconnect"}

        async def send(msg):
            sent.append(msg)
            await asyncio.sleep(0)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": f"/p/{token}/raw", "raw_path": b"", "query_string": b"",
            "headers": [], "server": ("t", 80), "client": ("c", 1), "root_path": "",
        }
        await app(scope, receive, send)

    asyncio.run(run())
    if before is not None:
        assert len(os.listdir("/proc/self/fd")) <= before + 1
