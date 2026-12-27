import pytest

from app.config import ConfigError, Settings
from app.lms.config import LmsConfig
from app.logging_setup import collect_secrets

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token", "TELEGRAM_ALLOWED_USER_ID": "1"}


def test_missing_token_disables_but_settings_load():
    s = Settings.from_env(BASE)
    assert not s.lms.enabled
    assert s.lms.reminder_stages_hours == (72, 24)
    assert not s.lms.grades_enabled and not s.lms.submit_enabled


def test_token_enables_and_is_secret():
    s = Settings.from_env({**BASE, "LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "lmssecret123"})
    assert s.lms.enabled
    assert "lmssecret123" not in repr(s)
    assert "lmssecret123" in collect_secrets(s)


@pytest.mark.parametrize(
    "var,value",
    [
        ("LMS_BASE_URL", "http://lms.example.com"),
        ("LMS_BASE_URL", "not a url"),
        ("LMS_SYNC_INTERVAL_MINUTES", "1"),
        ("LMS_SYNC_INTERVAL_MINUTES", "abc"),
        ("LMS_REMINDER_STAGES_HOURS", "72,x"),
        ("LMS_REMINDER_STAGES_HOURS", "0"),
        ("LMS_QUIET_START", "25:00"),
    ],
)
def test_invalid_values_name_variable_only(var, value):
    with pytest.raises(ConfigError) as err:
        Settings.from_env({**BASE, "LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", var: value})
    assert err.value.variable == var
    assert value not in str(err.value)


ON = {"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t"}


def test_stage_parsing_sorted_unique_and_off():
    assert LmsConfig.from_env({**ON, "LMS_REMINDER_STAGES_HOURS": "24, 72,24,6"}).reminder_stages_hours == (72, 24, 6)
    assert LmsConfig.from_env({**ON, "LMS_REMINDER_STAGES_HOURS": "off"}).reminder_stages_hours == ()


def test_materi_defaults_and_overrides():
    from app.lms.config import LmsConfig

    cfg = LmsConfig.from_env({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t"})
    assert (cfg.materi_download_enabled, cfg.materi_max_mb, cfg.materi_max_per_run) == (False, 20, 5)
    cfg = LmsConfig.from_env({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", "LMS_MATERI_DOWNLOAD_ENABLED": "true",
                              "LMS_MATERI_MAX_MB": "5", "LMS_MATERI_DIR": "/x"})
    assert cfg.materi_download_enabled and cfg.materi_max_mb == 5 and cfg.materi_dir == "/x"


def test_materi_invalid_values_name_variable_only():
    import pytest
    from app.config import ConfigError
    from app.lms.config import LmsConfig

    for name, value in [("LMS_MATERI_DOWNLOAD_ENABLED", "maybe"), ("LMS_MATERI_MAX_MB", "0"),
                        ("LMS_MATERI_MAX_PER_RUN", "abc")]:
        with pytest.raises(ConfigError) as exc:
            LmsConfig.from_env({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", name: value})
        assert name in str(exc.value) and value not in str(exc.value)
