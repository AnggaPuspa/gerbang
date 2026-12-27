"""Shared page shell: brand header, strict CSP, security headers. No script, no inline style."""
from __future__ import annotations

import os
from html import escape

from starlette.responses import HTMLResponse

from gateway.i18n import t
from gateway.static_routes import asset_url

TAGLINE = "MCP gateway"
DEFAULT_BRAND = "Gerbang"


def brand_name() -> str:
    """Product name shown on the OAuth pages. Override with GERBANG_BRAND_NAME."""
    return os.environ.get("GERBANG_BRAND_NAME", "").strip()[:40] or DEFAULT_BRAND


def csp(form_action: str = "'self'") -> str:
    return (
        "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; base-uri 'none'; "
        f"form-action {form_action}; frame-ancestors 'none'"
    )


def hidden(fields: dict[str, str]) -> str:
    return "".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">' for k, v in fields.items()
    )


def page(title: str, card: str, status: int, form_action: str = "'self'", body_class: str = "") -> HTMLResponse:
    cls = f' class="{body_class}"' if body_class else ""
    html = (
        f'<!doctype html><html lang="{t("html.lang")}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="dark"><meta name="theme-color" content="#141414">'
        f"<title>{escape(title)} | {escape(brand_name())}</title>"
        f'<link rel="icon" type="image/svg+xml" href="{asset_url("favicon.svg")}">'
        f'<link rel="icon" type="image/png" sizes="512x512" href="{asset_url("icon-512.png")}">'
        f'<link rel="apple-touch-icon" href="{asset_url("apple-touch-icon.png")}">'
        f'<link rel="stylesheet" href="{asset_url("css/app.css")}"></head>'
        f"<body{cls}><header class=\"brand\">"
        f'<img src="{asset_url("img/logo.svg")}" alt="" width="36" height="36">'
        f'<span class="brand-name">{escape(brand_name())}</span><span class="brand-note">{escape(TAGLINE)}</span></header>'
        f'<main class="card">{card}</main></body></html>'
    )
    return HTMLResponse(html, status_code=status, headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY",
        "Content-Security-Policy": csp(form_action), "Referrer-Policy": "no-referrer",
    })
