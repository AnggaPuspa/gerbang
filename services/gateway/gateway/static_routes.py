"""Serve the small, fixed set of gateway static assets (CSS, fonts, images).

Only files found under gateway/static at startup are servable, addressed by an exact allowlist of
relative paths. The request path is never joined to the filesystem.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

STATIC_ROOT = Path(__file__).resolve().parent / "static"
CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml", ".png": "image/png",
}
SUBDIRS = ("css", "fonts", "img")
ROOT_FILES = ("favicon.svg", "apple-touch-icon.png", "icon-512.png")
SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
CACHE = "public, max-age=31536000, immutable"


class StaticFiles:
    """Immutable snapshot of the allowed assets: relative path -> (bytes, content type, version)."""

    def __init__(self, root: Path = STATIC_ROOT) -> None:
        self.root = root.resolve()
        self.assets: dict[str, tuple[bytes, str, str]] = {}
        for rel in self._candidates():
            self._load(rel)

    def _candidates(self) -> list[str]:
        found = [name for name in ROOT_FILES if (self.root / name).exists()]
        for sub in SUBDIRS:
            d = self.root / sub
            if d.is_dir():
                found += [f"{sub}/{p.name}" for p in sorted(d.iterdir())]
        return found

    def _load(self, rel: str) -> None:
        path = self.root / rel
        ctype = CONTENT_TYPES.get(path.suffix.lower())
        if ctype is None or path.name.startswith(".") or path.is_symlink() or not path.is_file():
            return
        if not path.resolve().is_relative_to(self.root):
            return
        data = path.read_bytes()
        self.assets[rel] = (data, ctype, hashlib.sha256(data).hexdigest()[:10])

    def version(self, rel: str) -> str:
        return self.assets[rel][2] if rel in self.assets else ""

    def get(self, rel: str) -> tuple[bytes, str, str] | None:
        return self.assets.get(rel)


FILES = StaticFiles()


def asset_url(path: str) -> str:
    """Public URL of an asset (relative to the static root) with a cache-busting version."""
    rel = path.lstrip("/")
    prefix = "/" + rel if rel in ROOT_FILES else "/static/" + rel
    v = FILES.version(rel)
    return f"{prefix}?v={v}" if v else prefix


def _respond(rel: str) -> Response:
    asset = FILES.get(rel)
    if asset is None:
        return Response("Not found", status_code=404, media_type="text/plain")
    data, ctype, _ = asset
    headers = {"Content-Type": ctype, "X-Content-Type-Options": "nosniff", "Cache-Control": CACHE}
    if ctype == "image/svg+xml":
        headers["Content-Security-Policy"] = SVG_CSP
    return Response(data, headers=headers)


async def static_file(request: Request) -> Response:
    sub = request.path_params["sub"]
    name = request.path_params["name"]
    return _respond(f"{sub}/{name}") if sub in SUBDIRS else _respond("")


def _root_handler(rel: str):
    async def handler(request: Request) -> Response:
        return _respond(rel)
    return handler


async def favicon_ico(request: Request) -> Response:
    return _respond("favicon.svg")


routes = [
    Route("/static/{sub}/{name}", static_file),
    *[Route("/" + name, _root_handler(name)) for name in ROOT_FILES],
    Route("/favicon.ico", favicon_ico),
]
