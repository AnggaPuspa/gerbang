import asyncio
from datetime import datetime, timedelta

import httpx
import pytest

from app import scheduler as sched
from app.config import ConfigError, Settings
from app.lms.commands import format_lms_status
from app.lms.config import LmsConfig
from app.lms.sync import STATUS_DISABLED, STATUS_OK, STATUS_PAUSED, STATUS_SKIPPED, STATUS_TOKEN_ERROR
from tests.lms_helpers import FakeMoodle, fixture, make_config
from tests.test_lms_notify_sync import NOW, Sink, build

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token", "TELEGRAM_ALLOWED_USER_ID": "1"}
SITE = "core_webservice_get_site_info"


def run(c):
    return asyncio.run(c)


class App:
    def __init__(self, sync, settings):
        self.bot_data = {"lms_sync": sync, "settings": settings}


def jobs(env, with_sync=True):
    settings = Settings.from_env({**BASE, **env})
    app = App(object() if with_sync else None, settings)
    return {j.id: j for j in sched.build_scheduler(app, settings).get_jobs()}


# --- config -----------------------------------------------------------------


def test_defaults_and_overrides():
    cfg = LmsConfig.from_env({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t"})
    assert cfg.keepalive_enabled and cfg.keepalive_interval_hours == 6 and cfg.keepalive_active
    cfg = LmsConfig.from_env({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", "LMS_KEEPALIVE_ENABLED": "false"})
    assert not cfg.keepalive_active
    assert not LmsConfig.from_env({}).keepalive_active


@pytest.mark.parametrize(
    "var,value",
    [
        ("LMS_KEEPALIVE_ENABLED", "maybe"),
        ("LMS_KEEPALIVE_INTERVAL_HOURS", "0"),
        ("LMS_KEEPALIVE_INTERVAL_HOURS", "169"),
        ("LMS_KEEPALIVE_INTERVAL_HOURS", "abc"),
    ],
)
def test_invalid_values_name_variable(var, value):
    with pytest.raises(ConfigError) as err:
        Settings.from_env({**BASE, "LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", var: value})
    assert err.value.variable == var


# --- scheduler --------------------------------------------------------------


def test_job_registered_with_interval_and_jitter():
    job = jobs({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", "LMS_KEEPALIVE_INTERVAL_HOURS": "4"})[sched.LMS_KEEPALIVE_JOB_ID]
    assert job.trigger.interval == timedelta(hours=4)
    assert job.trigger.jitter == sched.KEEPALIVE_JITTER_SECONDS
    assert sched.LMS_SYNC_JOB_ID in jobs({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t"})  # independent job


def test_no_job_without_token_or_when_disabled():
    assert sched.LMS_KEEPALIVE_JOB_ID not in jobs({})
    assert sched.LMS_KEEPALIVE_JOB_ID not in jobs({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", "LMS_KEEPALIVE_ENABLED": "false"})
    assert sched.LMS_KEEPALIVE_JOB_ID not in jobs({"LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t"}, with_sync=False)


def test_job_swallows_failures():
    run(sched.lms_keepalive_job(object()))


# --- behaviour --------------------------------------------------------------


def test_success_is_silent_records_and_uses_one_call():
    moodle, sink = FakeMoodle(), Sink()
    sync, store = build(moodle, sink, NOW)
    assert run(sync.keepalive()).status == STATUS_OK
    assert moodle.functions() == [SITE] and sink.messages == []
    assert store.get_state("keepalive_status") == STATUS_OK
    assert store.get_state("keepalive_ts") == str(int(NOW.timestamp()))
    assert "Keepalive token" in format_lms_status(sync, int(NOW.timestamp()))


def test_runs_during_quiet_hours():
    from app.lms.format import LOCAL_TZ

    night = datetime(2025, 6, 10, 23, 30, tzinfo=LOCAL_TZ)
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, night)
    assert run(sync.keepalive()).status == STATUS_OK


def test_skipped_after_recent_sync_but_runs_when_stale():
    moodle, sink = FakeMoodle(), Sink()
    sync, store = build(moodle, sink, NOW)
    run(sync.run_once())
    n = len(moodle.requests)
    assert run(sync.keepalive()).status == STATUS_SKIPPED
    assert len(moodle.requests) == n
    store.set_state("last_ok_ts", str(int(NOW.timestamp()) - 7 * 3600))
    assert run(sync.keepalive()).status == STATUS_OK
    assert len(moodle.requests) == n + 1


def test_disabled_and_paused():
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, NOW, keepalive_enabled=False)
    assert run(sync.keepalive()).status == STATUS_DISABLED
    sync, _ = build(moodle, sink, NOW)
    run(sync.keepalive())
    assert not moodle.requests[1:]


def test_token_error_warns_once_and_pauses():
    moodle, sink = FakeMoodle({SITE: fixture("invalidtoken")}), Sink()
    sync, store = build(moodle, sink, NOW)
    assert run(sync.keepalive()).status == STATUS_TOKEN_ERROR
    assert len(sink.messages) == 1 and "invalidtoken" in sink.messages[0]
    assert "token baru" in sink.messages[0] and "tok-SECRET" not in sink.messages[0]
    assert store.get_state("keepalive_status") == "token_error"
    n = len(moodle.requests)
    assert run(sync.keepalive()).status == STATUS_PAUSED
    assert run(sync.run_once()).status == STATUS_PAUSED
    assert len(moodle.requests) == n and len(sink.messages) == 1


def test_transient_errors_alert_after_three_then_respect_cooldown():
    moodle, sink = FakeMoodle(), Sink()
    sync, store = build(moodle, sink, NOW)
    moodle.fail = lambda fn: httpx.ConnectTimeout("t")
    for _ in range(2):
        assert run(sync.keepalive()).status == "network_error"
    assert sink.messages == [] and store.get_state("paused_token_fp") is None
    run(sync.keepalive())
    assert len(sink.messages) == 1 and "3 kali" in sink.messages[0]
    run(sync.keepalive())
    assert len(sink.messages) == 1  # cooldown
    # recovery resets the counter
    moodle.fail = None
    assert run(sync.keepalive()).status == STATUS_OK
    assert store.get_state("keepalive_failures") == "0"


def test_alert_send_failure_retries():
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, NOW)
    moodle.fail = lambda fn: httpx.ConnectTimeout("t")
    sink.fail = True
    for _ in range(3):
        run(sync.keepalive())
    sink.fail = False
    run(sync.keepalive())
    assert len(sink.messages) == 1
