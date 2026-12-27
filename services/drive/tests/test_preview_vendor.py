"""Static checks of the viewer page and the vendored front-end libraries (no browser needed)."""

from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from app.preview.routes import STATIC_ROOT, STATIC_TYPES

REPO = Path(__file__).resolve().parent.parent
VENDOR = STATIC_ROOT / "vendor"
MANIFEST = json.loads((VENDOR / "manifest.json").read_text())


class _Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[dict[str, str | None]] = []
        self.urls: list[str] = []
        self.handlers: list[str] = []
        self.inline_style_tags = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        a = dict(attrs)
        if tag == "script":
            self.scripts.append(a)
        if tag == "style":
            self.inline_style_tags += 1
        for k, v in a.items():
            if k.startswith("on"):
                self.handlers.append(k)
            if k in ("src", "href", "action") and v:
                self.urls.append(v)
            if k == "style":
                self.inline_style_tags += 1


def _scan() -> _Scan:
    scan = _Scan()
    scan.feed((STATIC_ROOT / "viewer.html").read_text(encoding="utf-8"))
    return scan


def test_viewer_html_has_no_inline_script_or_handlers() -> None:
    scan = _scan()
    assert scan.handlers == []
    assert scan.inline_style_tags == 0
    for s in scan.scripts:
        assert s.get("src") or s.get("type") == "application/json"
        if s.get("type") == "application/json":
            assert s.get("nonce") == "{{NONCE}}"
    text = (STATIC_ROOT / "viewer.html").read_text(encoding="utf-8")
    assert "javascript:" not in text.lower()


def test_viewer_html_references_only_local_files_that_exist() -> None:
    for url in _scan().urls:
        assert not re.match(r"^(https?:)?//", url), url
        assert url.startswith("/p/static/"), url
        assert (STATIC_ROOT / url.removeprefix("/p/static/")).is_file(), url


def test_viewer_js_has_no_external_hosts_but_telegram_and_no_eval() -> None:
    js = (STATIC_ROOT / "viewer.js").read_text(encoding="utf-8")
    hosts = set(re.findall(r"https?://([a-z0-9.-]+)", js))
    assert hosts == {"telegram.org"}
    assert not re.search(r"\beval\s*\(|new Function\s*\(|document\.write", js)
    # content is only inserted through sanitized or library-generated HTML
    assert len(re.findall(r"\.innerHTML\s*=", js)) <= 6


def test_every_viewer_asset_path_exists() -> None:
    js = (STATIC_ROOT / "viewer.js").read_text(encoding="utf-8")
    block = js.split("var V = {", 1)[1].split("};", 1)[0]
    base = "vendor/"
    for m in re.finditer(r'BASE \+ "([^"]+)"', block):
        path = STATIC_ROOT / base / m.group(1)
        if m.group(1).endswith("/"):
            assert path.is_dir(), m.group(1)
        else:
            assert path.is_file(), m.group(1)
    for rel in ("pdf.min.mjs", "pdf.worker.min.mjs", "wasm/openjpeg.wasm"):
        assert (STATIC_ROOT / base / "pdfjs-dist-6.5.438" / rel).is_file()


def test_manifest_checksums_match_files() -> None:
    assert MANIFEST["libraries"]
    seen = set()
    for lib in MANIFEST["libraries"]:
        assert lib["license"] and lib["version"] and lib["source"]
        for f in lib["files"]:
            path = VENDOR / f["path"]
            data = path.read_bytes()
            assert hashlib.sha256(data).hexdigest() == f["sha256"], f["path"]
            assert len(data) == f["size"], f["path"]
            assert f["path"].startswith(f"{lib['name']}-{lib['version']}/")
            seen.add(f["path"])
    on_disk = {p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*") if p.is_file()}
    assert on_disk - seen == {"manifest.json"}, "vendored file missing from the manifest"


def test_servable_vendor_files_have_a_content_type() -> None:
    for lib in MANIFEST["libraries"]:
        for f in lib["files"]:
            name = Path(f["path"]).name
            if name.startswith("LICENSE"):
                continue
            assert Path(name).suffix.lower() in STATIC_TYPES, f["path"]


def test_third_party_notices_list_every_library() -> None:
    notices = (REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for lib in MANIFEST["libraries"]:
        assert f"## {lib['name']} {lib['version']}" in notices
        assert lib["license"] in notices
        for f in lib["files"]:
            assert f["sha256"] in notices
