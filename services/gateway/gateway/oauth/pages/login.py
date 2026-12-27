from __future__ import annotations

from html import escape

from starlette.responses import HTMLResponse

from .layout import hidden, page


def login_page(fields: dict[str, str], csrf: str, error: str = "", status: int = 200) -> HTMLResponse:
    err = f'<p class="alert" role="alert">{escape(error)}</p>' if error else ""
    card = (
        "<h1>Masuk</h1>"
        '<p class="lead">Masukkan kata sandi untuk melanjutkan.</p>' + err +
        '<form method="post" action="/authorize">'
        + hidden({**fields, "csrf": csrf, "action": "login"}) +
        '<div class="field"><label class="label" for="password">Kata sandi</label>'
        '<input class="input" id="password" name="password" type="password" '
        'autocomplete="current-password" required></div>'
        '<button class="btn btn-primary" type="submit">Masuk</button></form>'
    )
    return page("Masuk", card, status)
