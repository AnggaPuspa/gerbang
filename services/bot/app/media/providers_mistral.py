"""Mistral vision provider (active only when MISTRAL_API_KEY is set)."""
from __future__ import annotations

import base64
from typing import Any

import httpx

from app.media.chain import ProviderFailed
from app.media.providers import ChatCompletionsVision, retry_after_seconds


def mistral_vision(
    settings: Any, *, http: httpx.AsyncClient | None = None
) -> ChatCompletionsVision:
    m = settings.media
    return ChatCompletionsVision(
        m.mistral_api_key, m.mistral_base_url, m.mistral_vision_model,
        timeout=float(m.timeout_seconds), http=http,
    )


class MistralOcr:
    """Paid Mistral OCR for a whole PDF. Request shape: docs.mistral.ai/capabilities/document_ai/basic_ocr."""

    def __init__(
        self, api_key: str, base_url: str, model: str, *,
        pages: int = 2, timeout: float = 45.0, http: httpx.AsyncClient | None = None,
    ) -> None:
        self._key, self._model, self._pages = api_key, model, max(1, pages)
        self._url = base_url.rstrip("/") + "/ocr"
        self._timeout, self._http = timeout, http

    @property
    def configured(self) -> bool:
        return bool(self._key and self._model)

    async def read_pdf(self, pdf: bytes) -> str:
        url = "data:application/pdf;base64," + base64.b64encode(pdf).decode("ascii")
        try:
            body = {
                "model": self._model,
                "document": {"type": "document_url", "document_url": url},
                "pages": list(range(self._pages)),
                "include_blocks": False,
            }
            resp = await self._post(body)
        finally:
            del url
        if resp.status_code != 200:
            raise ProviderFailed(resp.status_code, retry_after_seconds(resp))
        return _markdown(resp)

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._key}"}
        if self._http is not None:
            return await self._http.post(self._url, headers=headers, json=body, timeout=self._timeout)
        async with httpx.AsyncClient() as client:
            return await client.post(self._url, headers=headers, json=body, timeout=self._timeout)


def _markdown(resp: httpx.Response) -> str:
    try:
        pages = resp.json()["pages"]
        return "\n\n".join(p["markdown"] for p in pages if isinstance(p.get("markdown"), str))
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def mistral_ocr(settings: Any, *, http: httpx.AsyncClient | None = None) -> MistralOcr | None:
    """Only when MEDIA_PAID_OCR=true and a key is set."""
    m = settings.media
    if not (m.paid_ocr and m.mistral_api_key):
        return None
    return MistralOcr(
        m.mistral_api_key, m.mistral_base_url, m.mistral_ocr_model,
        pages=m.scan_max_pages, timeout=float(m.timeout_seconds), http=http,
    )
