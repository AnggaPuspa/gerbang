from __future__ import annotations

from html import escape

from starlette.responses import HTMLResponse

from gateway.i18n import t

from .layout import page


def error_page(message: str, status: int = 400) -> HTMLResponse:
    card = (
        f"<h1>{escape(t('error.title'))}</h1>"
        f'<p class="lead">{escape(message)}</p>'
        f'<p class="muted">{escape(t("error.hint"))}</p>'
    )
    return page(t("error.title"), card, status, body_class="error-page")
