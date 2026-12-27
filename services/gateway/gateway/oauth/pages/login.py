from __future__ import annotations

from html import escape

from starlette.responses import HTMLResponse

from gateway.i18n import t

from .layout import hidden, page


def login_page(fields: dict[str, str], csrf: str, error: str = "", status: int = 200) -> HTMLResponse:
    err = f'<p class="alert" role="alert">{escape(error)}</p>' if error else ""
    card = (
        f"<h1>{escape(t('login.title'))}</h1>"
        f'<p class="lead">{escape(t("login.lead"))}</p>' + err +
        '<form method="post" action="/authorize">'
        + hidden({**fields, "csrf": csrf, "action": "login"}) +
        f'<div class="field"><label class="label" for="password">{escape(t("login.password"))}</label>'
        '<input class="input" id="password" name="password" type="password" '
        'autocomplete="current-password" required></div>'
        f'<button class="btn btn-primary" type="submit">{escape(t("login.submit"))}</button></form>'
    )
    return page(t("login.title"), card, status)
