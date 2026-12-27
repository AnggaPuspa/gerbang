import asyncio
from types import SimpleNamespace

import pytest

from app import scheduler as sched
from app.config import ConfigError, Settings


def _settings(**kw):
    return Settings(telegram_bot_token="t", allowed_user_id=1, **kw)


def test_jobs_registered_with_defaults():
    s = sched.build_scheduler(object(), _settings())
    ids = {j.id for j in s.get_jobs()}
    assert ids == {sched.HEALTH_JOB_ID, sched.ROUTINE_TICK_JOB_ID}
    assert str(s.timezone) == "Asia/Makassar"
    # Pending jobs (scheduler not started) inherit these defaults on start.
    assert s._job_defaults == {
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 900,
    }
    tick = s.get_job(sched.ROUTINE_TICK_JOB_ID)
    assert tick.trigger.interval.total_seconds() == 30
    assert tick.max_instances == 1 and tick.coalesce is True

def test_invalid_cron_rejected_by_config():
    env = {
        "TELEGRAM_BOT_TOKEN": "t",
        "TELEGRAM_ALLOWED_USER_ID": "1",
        "HEALTHCHECK_CRON": "not a cron",
    }
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_jobs_swallow_failures():
    app = SimpleNamespace(bot_data={}, bot=None)  # missing keys -> KeyError
    asyncio.run(sched.health_job(app))
    asyncio.run(sched.routine_tick(app))

