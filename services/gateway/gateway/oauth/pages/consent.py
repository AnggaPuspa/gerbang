from __future__ import annotations

from html import escape
from urllib.parse import urlsplit

from starlette.responses import HTMLResponse

from gateway.i18n import t

from .layout import hidden, page
from .scopes import describe, initials

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _avatar(name: str, logo_url: str | None) -> str:
    inner = f'<img src="{escape(logo_url)}" alt="" width="48" height="48">' if logo_url else escape(initials(name))
    return f'<span class="avatar" aria-hidden="true">{inner}</span>'


def _trust(kind: str | None, verified_host: str | None) -> str:
    if kind == "cimd" and verified_host:
        return f'<p><span class="badge">{escape(t("consent.verified", host=verified_host))}</span></p>'
    if kind == "dcr":
        return f'<p class="notice" role="note">{escape(t("consent.unverified"))}</p>'
    return ""


def _scopes(scope: str) -> str:
    items = "".join(
        f"<li><code>{escape(s)}</code>{' ' + escape(t) if t else ''}</li>" for s, t in describe(scope)
    )
    return f"<ul>{items}</ul>"


def consent_page(
    fields: dict[str, str], csrf: str, client_name: str, client_origin: str,
    redirect_uri: str, resource: str, scope: str,
    details: list[tuple[str, str]] | None = None,
    *, kind: str | None = None, logo_url: str | None = None, verified_host: str | None = None,
) -> HTMLResponse:
    parts = urlsplit(redirect_uri)
    redirect_origin = f"{parts.scheme}://{parts.netloc}"
    rows = [(t("consent.row.app"), client_name), (t("consent.row.origin"), client_origin),
            (t("consent.row.redirect"), parts.netloc), *(details or []),
            (t("consent.row.resource"), resource)]
    listing = "".join(
        f'<div class="info-row"><dt>{escape(k)}</dt><dd>{escape(v)}</dd></div>' for k, v in rows
    ) + f'<div class="info-row"><dt>{escape(t("consent.row.scopes"))}</dt><dd>{_scopes(scope)}</dd></div>'
    local = ""
    if (parts.hostname or "") in LOCAL_HOSTS:
        local = f'<p class="notice" role="note">{escape(t("consent.local"))}</p>'
    card = (
        f"<h1>{escape(t('consent.heading'))}</h1>"
        f'<p class="lead">{escape(t("consent.lead"))}</p>'
        f'<div class="client">{_avatar(client_name, logo_url)}<span class="client-name">{escape(client_name)}</span></div>'
        + _trust(kind, verified_host) + local +
        f'<dl class="info">{listing}</dl>'
        '<form method="post" action="/authorize">' + hidden({**fields, "csrf": csrf}) +
        '<div class="btn-row">'
        f'<button class="btn btn-primary" type="submit" name="action" value="approve">{escape(t("consent.approve"))}</button>'
        f'<button class="btn btn-secondary" type="submit" name="action" value="deny">{escape(t("consent.deny"))}</button>'
        "</div></form>"
    )
    return page(t("consent.title"), card, 200, form_action=f"'self' {redirect_origin}")
