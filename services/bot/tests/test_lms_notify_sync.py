import asyncio
from datetime import datetime, timedelta, timezone

import httpx

from app.lms.client import MoodleClient
from app.lms.format import LOCAL_TZ, format_deadline
from app.lms.models import Assignment
from app.lms.notify import (
    SNOOZE_KEY,
    in_quiet_hours,
    notify_due,
    plan_notices,
)
from app.lms.schedule_source import PayloadScheduleSource
from app.lms.store import LmsStore
from app.lms.sync import STATUS_OK, STATUS_PAUSED, STATUS_TOKEN_ERROR, LmsSync, start_of_today_ts
from tests.conftest import FakeClock
from tests.lms_helpers import FakeMoodle, fixture, make_config, no_sleep

H = 3600
DEADLINE = 1_750_000_000  # 2025-06-15 15:06:40 UTC


def A(i="assign:1", deadline=DEADLINE, name="Tugas"):
    return Assignment(i, 1, "Matkul", name, deadline)


def run(c):
    return asyncio.run(c)


# --- planning ---------------------------------------------------------------


def stages_of(plan):
    return {k: [a.id for a in v] for k, v in plan.groups.items()}


def test_plan_new_and_silent_stages():
    store = LmsStore(":memory:")
    plan = plan_notices([A()], store.is_claimed, DEADLINE - 30 * H, (72, 24))
    assert stages_of(plan) == {"new": ["assign:1"]}
    assert [s for _, s in plan.silent] == ["h72"]


def test_plan_first_seen_under_24h_only_24_stage_after_new():
    store = LmsStore(":memory:")
    store.claim("assign:1", "new", DEADLINE, 0)
    plan = plan_notices([A()], store.is_claimed, DEADLINE - 10 * H, (72, 24))
    assert stages_of(plan) == {"h24": ["assign:1"]}
    assert [s for _, s in plan.silent] == ["h72"]


def test_plan_ignores_past_deadline_and_merges_same_stage():
    store = LmsStore(":memory:")
    for i in ("a", "b"):
        store.claim(i, "new", DEADLINE, 0)
    plan = plan_notices([A("a"), A("b"), A("c", DEADLINE - 30 * H)], store.is_claimed, DEADLINE - 20 * H, (72, 24))
    assert stages_of(plan) == {"h24": ["a", "b"]}


def test_quiet_hours_wrap():
    def at(h, m=0):
        return datetime(2025, 1, 1, h, m, tzinfo=LOCAL_TZ)

    assert in_quiet_hours(at(23), "22:00", "06:00")
    assert in_quiet_hours(at(5, 59), "22:00", "06:00")
    assert not in_quiet_hours(at(6), "22:00", "06:00")
    assert not in_quiet_hours(at(12), "22:00", "06:00")
    assert in_quiet_hours(at(2), "01:00", "03:00")
    assert not in_quiet_hours(at(2), "05:00", "05:00")


# --- delivery ---------------------------------------------------------------


class Sink:
    def __init__(self):
        self.messages: list[str] = []
        self.markups: list[object] = []
        self.fail = False

    async def __call__(self, text, markup=None):
        if self.fail:
            raise RuntimeError("telegram down")
        self.messages.append(text)
        self.markups.append(markup)


def notify(store, items, sink, now_ts, baseline=False, quiet=("22:00", "06:00")):
    return run(
        notify_due(
            store, items, sink, now_ts=now_ts, stages=(72, 24),
            quiet_start=quiet[0], quiet_end=quiet[1], baseline=baseline,
        )
    )


DAYTIME = int(datetime(2025, 6, 12, 14, 0, tzinfo=LOCAL_TZ).timestamp())
D = int(datetime(2025, 6, 15, 12, 0, tzinfo=LOCAL_TZ).timestamp())  # 70h after DAYTIME


def test_new_then_stage_then_no_duplicates_across_restart(tmp_path):
    path = str(tmp_path / "lms.db")
    sink = Sink()
    store = LmsStore(path)
    a = A(deadline=D)
    assert notify(store, [a], sink, DAYTIME) == 1
    assert "Tugas baru" in sink.messages[0]
    assert notify(store, [a], sink, DAYTIME + H) == 0  # idempotent
    store.close()
    store = LmsStore(path)  # restart
    assert notify(store, [a], sink, DAYTIME + H) == 0
    assert notify(store, [a], sink, D - 23 * H) == 1
    assert "24 jam" in sink.messages[-1]
    assert notify(store, [a], sink, D - 22 * H) == 0
    assert len(sink.messages) == 2


def test_send_failure_releases_claim_and_retries():
    store, sink = LmsStore(":memory:"), Sink()
    a = A(deadline=D)
    sink.fail = True
    assert notify(store, [a], sink, DAYTIME) == 0
    assert not store.is_claimed(a.id, "new", D)
    sink.fail = False
    assert notify(store, [a], sink, DAYTIME + 60) == 1


def test_deadline_change_reopens_stages():
    store, sink = LmsStore(":memory:"), Sink()
    notify(store, [A(deadline=D)], sink, D - 23 * H)
    n = len(sink.messages)
    notify(store, [A(deadline=D + 48 * H)], sink, D - 22 * H)
    assert len(sink.messages) == n + 1
    assert "Tugas baru" in sink.messages[-1]


def test_baseline_sends_nothing_but_records():
    store, sink = LmsStore(":memory:"), Sink()
    a = A(deadline=D)
    assert notify(store, [a], sink, DAYTIME, baseline=True) == 0
    assert sink.messages == []
    assert notify(store, [a], sink, DAYTIME + H) == 0
    assert notify(store, [a], sink, D - 23 * H) == 1  # 24h stage still fires


def test_quiet_hours_defer_not_drop():
    store, sink = LmsStore(":memory:"), Sink()
    a = A(deadline=D)
    night = int(datetime(2025, 6, 12, 23, 0, tzinfo=LOCAL_TZ).timestamp())
    assert notify(store, [a], sink, night) == 0
    assert not store.is_claimed(a.id, "new", D)
    morning = int(datetime(2025, 6, 13, 7, 0, tzinfo=LOCAL_TZ).timestamp())
    assert notify(store, [a], sink, morning) == 1


def test_snooze_defers():
    store, sink = LmsStore(":memory:"), Sink()
    store.set_state(SNOOZE_KEY, str(DAYTIME + 3 * H))
    a = A(deadline=D)
    assert notify(store, [a], sink, DAYTIME) == 0
    assert notify(store, [a], sink, DAYTIME + 4 * H) == 1


def test_merged_message_and_format():
    store, sink = LmsStore(":memory:"), Sink()
    notify(store, [A("a", D, "Satu"), A("b", D + H, "Dua")], sink, DAYTIME)
    assert len(sink.messages) == 1
    assert "Satu" in sink.messages[0] and "Dua" in sink.messages[0]
    assert format_deadline(D) in sink.messages[0]
    assert "WITA" in sink.messages[0]


# --- sync -------------------------------------------------------------------


def build(moodle, sink, now, store=None, **cfg):
    config = make_config(**cfg)
    client = MoodleClient(config, transport=moodle.transport(), sleep=no_sleep, jitter=lambda: 0.0)
    store = store or LmsStore(":memory:")
    sync = LmsSync(config, store, client, PayloadScheduleSource(), sink, FakeClock(now))
    return sync, store


def at(dt):
    return dt.astimezone(timezone.utc)


NOW = at(datetime(2025, 6, 10, 9, 0, tzinfo=LOCAL_TZ))


def test_sync_ok_baseline_then_new():
    moodle, sink = FakeMoodle(), Sink()
    sync, store = build(moodle, sink, NOW)
    r = run(sync.run_once())
    assert (r.status, r.courses, r.assignments, r.schedule, r.sent) == (STATUS_OK, 2, 2, 3, 0)
    assert sink.messages == []  # baseline
    assert [a.id for a in store.list_assignments()] == ["assign:5", "assign:6"]
    assert store.get_state("last_status") == STATUS_OK
    events = fixture("action_events")
    events["events"].append(
        {"id": 905, "name": "Tugas Baru is due", "eventtype": "due", "modulename": "assign",
         "instance": 7, "timesort": 1750300000, "course": {"id": 11, "fullname": "Pemrograman Web"}}
    )
    moodle.responses["core_calendar_get_action_events_by_timesort"] = events
    assert run(sync.run_once()).sent == 1
    assert "Tugas Baru" in sink.messages[0]


def test_sync_submitted_task_vanishes():
    moodle, sink = FakeMoodle(), Sink()
    sync, store = build(moodle, sink, NOW)
    run(sync.run_once())
    events = fixture("action_events")
    events["events"] = events["events"][:1]
    moodle.responses["core_calendar_get_action_events_by_timesort"] = events
    run(sync.run_once())
    assert [a.id for a in store.list_assignments()] == ["assign:5"]


def test_sync_uses_start_of_today_wita_and_sequential_requests():
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, NOW)
    run(sync.run_once())
    req = next(r for r in moodle.requests if "action_events" in r["wsfunction"])
    assert int(req["timesortfrom"]) == start_of_today_ts(NOW)
    assert req["limitnum"] == "50"
    assert start_of_today_ts(NOW) == int(datetime(2025, 6, 10, 0, 0, tzinfo=LOCAL_TZ).timestamp())
    assert moodle.functions()[:2] == ["core_webservice_get_site_info", "core_enrol_get_users_courses"]


def test_token_error_alerts_once_and_pauses_until_token_changes():
    moodle, sink = FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")}), Sink()
    sync, store = build(moodle, sink, NOW)
    assert run(sync.run_once()).status == STATUS_TOKEN_ERROR
    assert len(sink.messages) == 1 and "invalidtoken" in sink.messages[0]
    assert "tok-SECRET" not in sink.messages[0]
    n = len(moodle.requests)
    assert run(sync.run_once()).status == STATUS_PAUSED
    assert len(moodle.requests) == n and len(sink.messages) == 1
    # new token (same db) resumes
    moodle2 = FakeMoodle()
    sync2, _ = build(moodle2, sink, NOW, store=store, token="another-token")
    assert run(sync2.run_once()).status == STATUS_OK


def test_token_alert_send_failure_retries_next_run():
    moodle, sink = FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")}), Sink()
    sink.fail = True
    sync, _ = build(moodle, sink, NOW)
    run(sync.run_once())
    sink.fail = False
    assert run(sync.run_once()).status == STATUS_TOKEN_ERROR
    assert len(sink.messages) == 1
    assert run(sync.run_once()).status == STATUS_PAUSED


def test_timeout_records_error_and_keeps_data():
    moodle, sink = FakeMoodle(), Sink()
    sync, store = build(moodle, sink, NOW)
    run(sync.run_once())
    moodle.fail = lambda fn: httpx.ConnectTimeout("t")
    assert run(sync.run_once()).status == "network_error"
    assert store.get_state("last_status") == "network_error"
    assert len(store.list_assignments()) == 2


def test_empty_payload_and_disabled():
    moodle, sink = FakeMoodle({"core_enrol_get_users_courses": [], "core_calendar_get_action_events_by_timesort": {}}), Sink()
    sync, store = build(moodle, sink, NOW)
    r = run(sync.run_once())
    assert (r.status, r.courses, r.assignments) == (STATUS_OK, 0, 0)
    disabled = LmsSync(make_config(token=""), store, None, PayloadScheduleSource(), sink, FakeClock(NOW))
    assert run(disabled.run_once()).status == "disabled"


def test_listener_called_after_ok():
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, NOW)
    calls = []

    async def listener():
        calls.append(1)

    sync.listeners.append(listener)
    run(sync.run_once())
    assert calls == [1]
