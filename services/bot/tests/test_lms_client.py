import asyncio

import httpx
import pytest

from app.lms.client import (
    ALLOWED_FUNCTIONS,
    LmsApiError,
    LmsFunctionNotAllowed,
    LmsNetworkError,
    LmsTokenError,
    MoodleClient,
)
from tests.lms_helpers import TOKEN, FakeMoodle, fixture, make_config, no_sleep


def make(moodle: FakeMoodle) -> MoodleClient:
    return MoodleClient(make_config(), transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)


def run(coro):
    return asyncio.run(coro)


def test_token_in_post_body_only():
    m = FakeMoodle()
    run(make(m).site_info())
    assert m.requests[0]["wstoken"] == TOKEN
    assert TOKEN not in m.urls[0]
    assert m.raw[0].method == "POST"
    assert "gerbang-bot" in m.raw[0].headers["user-agent"]


def test_allowlist_is_read_only():
    assert all(not f.startswith(("core_user_update", "mod_assign_save")) for f in ALLOWED_FUNCTIONS)
    m = FakeMoodle()
    with pytest.raises(LmsFunctionNotAllowed):
        run(make(m).call("mod_assign_save_submission", {}))
    assert m.requests == []


@pytest.mark.parametrize("code", ["invalidtoken", "invalidtokensession", "usernotfullysetup", "suspended"])
def test_token_errors(code):
    m = FakeMoodle({"core_webservice_get_site_info": {"exception": "x", "errorcode": code}})
    with pytest.raises(LmsTokenError) as err:
        run(make(m).site_info())
    assert TOKEN not in str(err.value)


def test_other_moodle_error():
    m = FakeMoodle({"core_course_get_contents": {"exception": "x", "errorcode": "nopermissions"}})
    with pytest.raises(LmsApiError):
        run(make(m).course_contents(1))


def test_timeout_retries_then_network_error():
    m = FakeMoodle()
    m.fail = lambda fn: httpx.ReadTimeout("slow")
    with pytest.raises(LmsNetworkError) as err:
        run(make(m).site_info())
    assert len(m.requests) == 3
    assert TOKEN not in str(err.value)


def test_5xx_then_success():
    m = FakeMoodle()
    calls = {"n": 0}

    def fail(fn):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] == 1 else None

    m.fail = fail
    assert run(make(m).site_info())["userid"] == 77
    assert len(m.requests) == 2


def test_invalid_json_is_network_error():
    m = FakeMoodle()
    m.fail = lambda fn: httpx.Response(200, content=b"<html>")
    with pytest.raises(LmsNetworkError):
        run(make(m).site_info())


def test_empty_payloads_are_tolerated():
    m = FakeMoodle({"core_enrol_get_users_courses": {}, "core_calendar_get_action_events_by_timesort": []})
    c = make(m)
    assert run(c.users_courses(1)) == []
    assert run(c.action_events(0)) == {}


def test_params_flattened():
    m = FakeMoodle({"core_enrol_get_users_courses": fixture("courses")})
    run(make(m).users_courses(77))
    assert m.requests[0]["userid"] == "77"
