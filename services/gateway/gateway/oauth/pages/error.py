from __future__ import annotations

from html import escape

from starlette.responses import HTMLResponse

from .layout import page


def error_page(message: str, status: int = 400) -> HTMLResponse:
    card = (
        "<h1>Permintaan tidak valid</h1>"
        f'<p class="lead">{escape(message)}</p>'
        '<p class="muted">Mulai ulang dari aplikasi.</p>'
    )
    return page("Permintaan tidak valid", card, status, body_class="error-page")
