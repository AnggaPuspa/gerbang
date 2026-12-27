from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

# Fixtures assume a fixed UTC+8 zone and a profile bank named "personal". Pin them before
# any ``app`` import reads the environment. tests/test_generalization.py covers the
# generic defaults in a clean subprocess.
os.environ["GERBANG_TIMEZONE"] = "Asia/Makassar"
os.environ["GERBANG_BANK_PROFILE"] = "personal"
# Most assertions use the Indonesian catalog; tests/test_i18n.py covers English.
os.environ["GERBANG_LANG"] = "id"

from app.config import Settings
from app.ingest import IngestService
from app.mapping import BankMapper
from app.paths import Drive
from app.state import StateStore
from tests.helpers import build_sample_drive

TOKEN = "test-token-0123456789abcdef-XYZ"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def drive_root(tmp_path: Path) -> Path:
    return build_sample_drive(tmp_path / "drive")


@pytest.fixture
def settings(tmp_path: Path, drive_root: Path) -> Settings:
    return Settings(
        drive_mcp_token=TOKEN,
        drive_root=drive_root,
        state_db=tmp_path / "state" / "bridge.db",
        allowed_hosts=("testserver", "localhost", "127.0.0.1"),
        hindsight_api_url="",
        hindsight_api_key="",
        project_banks=("wiki-beta", "quiz-gamma", "app-delta", "app-alpha"),
    )


@pytest.fixture
def active_settings(settings: Settings) -> Settings:
    return replace(
        settings,
        hindsight_api_url="http://hindsight.test:8888",
        hindsight_api_key="tenant-key-for-tests",
    )


@pytest.fixture
def drive(drive_root: Path) -> Drive:
    return Drive(drive_root)


@pytest.fixture
def store(settings: Settings):
    s = StateStore(settings.state_db)
    yield s
    s.close()


@pytest.fixture
def mapper(settings: Settings) -> BankMapper:
    return BankMapper(settings.project_banks, settings.exclude_paths)


@pytest.fixture
def ingest(settings: Settings, drive: Drive, store: StateStore, mapper: BankMapper) -> IngestService:
    return IngestService(settings, drive, store, mapper)
