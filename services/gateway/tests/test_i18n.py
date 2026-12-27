"""GERBANG_LANG: catalog parity, default language and both languages on the OAuth pages."""
from __future__ import annotations

import logging
import string
from typing import Any

import pytest

from gateway.i18n import catalog, current_lang, t
from gateway.i18n.en import MESSAGES as EN
from gateway.i18n.id import MESSAGES as ID
from gateway.oauth import pages


def _fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_catalog_keys_are_identical() -> None:
    assert set(EN) == set(ID)


def test_catalog_placeholders_are_identical() -> None:
    assert {k: _fields(v) for k, v in EN.items()} == {k: _fields(v) for k, v in ID.items()}


def test_default_language_is_english(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GERBANG_LANG", raising=False)
    assert current_lang() == "en"
    assert t("login.title") == "Sign in"


def test_unknown_language_falls_back_with_one_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("GERBANG_LANG", "xx-unknown")
    with caplog.at_level(logging.WARNING, logger="gateway.i18n"):
        assert current_lang() == "en"
        assert current_lang() == "en"
    assert len([r for r in caplog.records if "xx-unknown" in r.getMessage()]) == 1


def test_catalog_selected_by_language() -> None:
    assert catalog("id") is ID and catalog("en") is EN


def _body(response: Any) -> str:
    return response.body.decode()


@pytest.mark.parametrize(("lang", "expected"), [("en", "Sign in"), ("id", "Masuk")])
def test_login_page_in_both_languages(monkeypatch: pytest.MonkeyPatch, lang: str, expected: str) -> None:
    monkeypatch.setenv("GERBANG_LANG", lang)
    html = _body(pages.login_page({}, "csrf-token"))
    assert f"<h1>{expected}</h1>" in html and f'<html lang="{lang}">' in html


@pytest.mark.parametrize(
    ("lang", "heading", "approve", "deny"),
    [("en", "Allow access?", "Allow", "Deny"), ("id", "Izinkan akses?", "Izinkan", "Tolak")],
)
def test_consent_page_in_both_languages(
    monkeypatch: pytest.MonkeyPatch, lang: str, heading: str, approve: str, deny: str
) -> None:
    monkeypatch.setenv("GERBANG_LANG", lang)
    html = _body(
        pages.consent_page(
            {}, "csrf", "Demo", "https://client.example", "http://localhost:8123/cb",
            "https://gw.example/mcp", "mcp", kind="dcr",
        )
    )
    assert f"<h1>{heading}</h1>" in html
    assert f'value="approve">{approve}</button>' in html and f'value="deny">{deny}</button>' in html
    assert t("consent.unverified") in html.replace("&#x27;", "'")
    assert t("scope.mcp") in html and t("consent.local") in html


@pytest.mark.parametrize(
    ("lang", "title"), [("en", "Invalid request"), ("id", "Permintaan tidak valid")]
)
def test_error_page_in_both_languages(monkeypatch: pytest.MonkeyPatch, lang: str, title: str) -> None:
    monkeypatch.setenv("GERBANG_LANG", lang)
    response = pages.error_page(t("error.too_many"), 429)
    assert response.status_code == 429
    assert f"<h1>{title}</h1>" in _body(response)


def test_login_error_message_follows_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GERBANG_LANG", "en")
    assert "Wrong password" in _body(pages.login_page({}, "c", t("login.error"), 401))
    monkeypatch.setenv("GERBANG_LANG", "id")
    assert "Kata sandi salah" in _body(pages.login_page({}, "c", t("login.error"), 401))
