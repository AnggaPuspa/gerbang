from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from gateway.static_routes import FILES, STATIC_ROOT, StaticFiles, asset_url

CSS = (STATIC_ROOT / "css" / "app.css").read_text()

ASSETS = [
    ("/static/css/app.css", "text/css; charset=utf-8"),
    ("/static/img/logo.svg", "image/svg+xml"),
    ("/favicon.svg", "image/svg+xml"),
    ("/favicon.ico", "image/svg+xml"),
    ("/apple-touch-icon.png", "image/png"),
    ("/icon-512.png", "image/png"),
]


@pytest.mark.parametrize(("path", "ctype"), ASSETS)
async def test_asset_headers(client: httpx.AsyncClient, path: str, ctype: str) -> None:
    r = await client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"] == ctype
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    if ctype == "image/svg+xml":
        assert r.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    assert len(r.content) > 0


async def test_png_magic(client: httpx.AsyncClient) -> None:
    assert (await client.get("/icon-512.png")).content[:4] == b"\x89PNG"


async def test_mcp_still_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.post("/mcp", json={})).status_code == 401


async def test_asset_url_versioned() -> None:
    assert re.fullmatch(r"/static/css/app\.css\?v=[0-9a-f]{10}", asset_url("css/app.css"))
    assert re.fullmatch(r"/favicon\.svg\?v=[0-9a-f]{10}", asset_url("favicon.svg"))


@pytest.mark.parametrize("path", [
    "/static/../gateway/config.py", "/static/%2e%2e/gateway/config.py", "/static/%252e%252e/gateway/config.py",
    "/static/css/..%2f..%2fconfig.py", "/static/css/%2e%2e%2fapp.css", "/static/css/..\\app.css",
    "/static/css%5capp.css", "/static//etc/passwd", "/static/css//etc/passwd", "/static/css/app.css%00",
    "/static/css/app.css%00.png", "/static/css/", "/static/css", "/static/", "/static/fonts/.hidden",
    "/static/css/.app.css", "/static/css/missing.css", "/static/other/app.css",
    "/static/css/%2fetc%2fpasswd", "/static/css/app.css/..", "/static/LICENSE-OFL.txt",
])
async def test_traversal_rejected(client: httpx.AsyncClient, path: str) -> None:
    r = await client.get(path)
    assert r.status_code in (400, 404)
    assert b"SECRET" not in r.content and b"OWNER_PASSWORD" not in r.content


def test_symlink_hidden_and_extension_rules(tmp_path: Path) -> None:
    root = tmp_path / "static"
    (root / "css").mkdir(parents=True)
    outside = tmp_path / "secret.css"
    outside.write_text("secret")
    (root / "css" / "ok.css").write_text("a{}")
    (root / "css" / "link.css").symlink_to(outside)
    (root / "css" / ".hidden.css").write_text("x")
    (root / "css" / "note.txt").write_text("x")
    (root / "css" / "nested").mkdir()
    (root / "css" / "nested" / "deep.css").write_text("x")
    (root / "img").symlink_to(tmp_path)
    files = StaticFiles(root)
    assert sorted(files.assets) == ["css/ok.css"]


# ---- token architecture ----
def _blocks(css: str) -> list[tuple[str, str]]:
    return re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S))


def _root_blocks() -> list[str]:
    return [body for sel, body in _blocks(CSS) if sel.strip() == ":root"]


RAW_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla)\(")


def test_primitives_hold_raw_values_and_semantics_reference_only_primitives() -> None:
    primitives, semantic = _root_blocks()
    assert all(d.startswith("--p-") for d in re.findall(r"(--[\w-]+)\s*:", primitives))
    for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", semantic):
        assert not name.startswith("--p-")
        assert re.fullmatch(r"var\(--p-[\w-]+\)", value.strip()), (name, value)
    for needed in ("surface-page", "surface-card", "text-primary", "text-muted", "text-lead", "accent",
                   "border-subtle", "border-strong", "button-primary-bg", "button-primary-text",
                   "button-secondary-border", "focus-ring", "status-warning", "status-error"):
        assert f"--{needed}:" in semantic


def test_no_raw_colors_outside_primitives() -> None:
    rest = [(s, b) for s, b in _blocks(CSS) if s.strip() != ":root" and "@font-face" not in s]
    for sel, body in rest:
        assert not RAW_COLOR.search(body), sel
    assert not RAW_COLOR.search(" ".join(_root_blocks()[1:]))


def test_components_use_only_semantic_tokens() -> None:
    for sel, body in _blocks(CSS):
        if sel.strip() == ":root":
            continue
        assert "var(--p-" not in body, sel


def test_required_behaviors_in_css() -> None:
    for needle in ("color-scheme: dark", "prefers-reduced-motion", "scale(0.98)",
                   ":focus-visible", "outline-offset: 3px", "overflow-wrap: anywhere", "min-height: var(--control-height)"):
        assert needle in CSS
    assert not re.search(r"https?://", CSS)
    assert len(CSS.splitlines()) < 300


# ---- WCAG contrast ----
def _prim() -> dict[str, str]:
    return dict(re.findall(r"(--p-color-[\w-]+)\s*:\s*(#[0-9a-fA-F]+);", _root_blocks()[0]))


def _sem() -> dict[str, str]:
    prim = _prim()
    return {n: prim[re.search(r"var\((--p-[\w-]+)\)", v).group(1)]  # type: ignore[union-attr]
            for n, v in re.findall(r"--([\w-]+)\s*:\s*(var\(--p-color-[\w-]+\))", _root_blocks()[1])}


def _rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _lum(c: tuple[float, float, float]) -> float:
    lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _over(fg_hex: str, bg_hex: str) -> tuple[float, float, float]:
    """Composite a possibly translucent fg (#RRGGBBAA) over an opaque bg."""
    h = fg_hex.lstrip("#")
    a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    f, b = _rgb(h[:6]), _rgb(bg_hex)
    return tuple(f[i] * a + b[i] * (1 - a) for i in range(3))  # type: ignore[return-value]


def ratio(fg: str, bg: str) -> float:
    a, b = _lum(_over(fg, bg)), _lum(_rgb(bg))
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


TEXT_PAIRS = [
    ("text-primary", "surface-page"), ("text-primary", "surface-card"), ("text-muted", "surface-card"),
    ("text-muted", "surface-page"), ("text-lead", "surface-card"), ("accent", "surface-card"),
    ("accent", "surface-page"), ("status-warning", "surface-card"), ("status-warning", "surface-page"),
    ("status-error", "surface-card"), ("status-error", "surface-page"), ("button-primary-text", "button-primary-bg"),
]


@pytest.mark.parametrize(("fg", "bg"), TEXT_PAIRS)
def test_text_contrast_aa(fg: str, bg: str) -> None:
    sem = _sem()
    r = ratio(sem[fg], sem[bg])
    print(f"contrast {fg} on {bg}: {r:.2f}")
    assert r >= 4.5


def test_hover_button_text_contrast() -> None:
    sem = _sem()  # primary hover background is text-primary (white)
    assert ratio(sem["button-primary-text"], sem["text-primary"]) >= 4.5


def test_non_text_contrast() -> None:
    sem = _sem()
    r_ring = ratio(sem["focus-ring"], sem["surface-page"])
    r_ring_card = ratio(sem["focus-ring"], sem["surface-card"])
    print(f"contrast focus-ring on page {r_ring:.2f}, on card {r_ring_card:.2f}")
    assert r_ring >= 3 and r_ring_card >= 3
    # Decorative card borders (border-subtle/strong) are not required to meet 3:1; input borders
    # fall back to text-muted on hover. Report them for the record.
    print(f"contrast border-strong on card {ratio(sem['border-strong'], sem['surface-card']):.2f}")


def test_files_snapshot_has_expected_assets() -> None:
    for rel in ("css/app.css", "img/logo.svg", "favicon.svg",
                "apple-touch-icon.png", "icon-512.png"):
        assert FILES.get(rel) is not None, rel
