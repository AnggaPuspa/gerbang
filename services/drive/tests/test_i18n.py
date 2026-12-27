"""GERBANG_LANG: catalog parity, default language and both languages on the LMS tools."""
from __future__ import annotations

import logging
import string
from pathlib import Path

import pytest
from mcp import Client

from app.i18n import catalog, current_lang, t
from app.i18n_en import MESSAGES as EN
from app.i18n_id import MESSAGES as ID
from tests.test_lms_tools import HOUR, call, client, snapshot, write_snapshot  # noqa: F401

pytestmark = pytest.mark.anyio


def _fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_catalog_keys_are_identical() -> None:
    assert set(EN) == set(ID)


def test_catalog_placeholders_are_identical() -> None:
    assert {k: _fields(v) for k, v in EN.items()} == {k: _fields(v) for k, v in ID.items()}


def test_default_language_is_english(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GERBANG_LANG", raising=False)
    assert current_lang() == "en"
    assert t("preview.not_found") == "File not found."


def test_unknown_language_falls_back_with_one_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("GERBANG_LANG", "xx-unknown")
    with caplog.at_level(logging.WARNING, logger="bridge.i18n"):
        assert current_lang() == "en"
        assert current_lang() == "en"
    assert len([r for r in caplog.records if "xx-unknown" in r.getMessage()]) == 1


def test_catalog_selected_by_language() -> None:
    assert catalog("id") is ID and catalog("en") is EN


@pytest.mark.parametrize(
    ("lang", "expected"),
    [("en", "LMS data is not available"), ("id", "Data LMS belum tersedia")],
)
async def test_missing_snapshot_message_follows_language(
    client: Client, monkeypatch: pytest.MonkeyPatch, lang: str, expected: str  # noqa: F811
) -> None:
    monkeypatch.setenv("GERBANG_LANG", lang)
    data = await call(client, "lms_tugas")
    assert data["status"] == "missing" and data["message"].startswith(expected)


@pytest.mark.parametrize(
    ("lang", "stale", "empty"),
    [("en", "has not been updated for 5 hours", "No classes for"), ("id", "5 jam tidak diperbarui", "Tidak ada jadwal")],
)
async def test_stale_warning_and_empty_schedule_follow_language(
    client: Client, drive_root: Path, monkeypatch: pytest.MonkeyPatch, lang: str, stale: str, empty: str  # noqa: F811
) -> None:
    monkeypatch.setenv("GERBANG_LANG", lang)
    write_snapshot(drive_root, snapshot(), age=5 * HOUR)
    data = await call(client, "lms_jadwal", hari="senin")
    assert stale in data["message"] and empty in data["info"]


async def test_english_day_names_are_accepted(
    client: Client, drive_root: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("GERBANG_LANG", "en")
    write_snapshot(drive_root, snapshot())
    assert (await call(client, "lms_jadwal", hari="Wednesday"))["count"] == 2
    assert (await call(client, "lms_jadwal", hari="tomorrow"))["hari"] == "tomorrow"
    assert (await call(client, "lms_jadwal", hari="today"))["hari"] == "today"


@pytest.mark.parametrize(
    ("lang", "message"),
    [("en", "The LMS service cannot be reached right now. Try again later."),
     ("id", "Layanan LMS sedang tidak dapat dihubungi. Coba lagi nanti.")],
)
def test_live_client_message_follows_language(monkeypatch: pytest.MonkeyPatch, lang: str, message: str) -> None:
    monkeypatch.setenv("GERBANG_LANG", lang)
    assert t("lms.unavailable") == message
