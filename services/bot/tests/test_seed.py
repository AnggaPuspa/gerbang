"""Property 31: seeding is idempotent and independent of later environment values."""
from __future__ import annotations

import tempfile
from datetime import datetime, time, timezone
from pathlib import Path
from types import SimpleNamespace

from hypothesis import given, settings as hsettings, strategies as st

from app.routines.repo import RoutineRepo
from app.routines.seed import seed_default_routines
from app.store import Store
from tests.conftest import FakeClock

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)

_hhmm = st.builds(lambda h, m: f"{h:02d}:{m:02d}", st.integers(0, 23), st.integers(0, 59))
_cfg = st.fixed_dictionaries(
    {
        "study_refresher_enabled": st.booleans(),
        "study_refresher_time": _hhmm,
        "morning_brief_enabled": st.booleans(),
        "morning_brief_time": _hhmm,
    }
)


def _by_name(repo: RoutineRepo) -> dict[str, list]:
    out: dict[str, list] = {}
    for r in repo.list_routines():
        out.setdefault(r.name, []).append(r)
    return out


def _check(first, later, delete_refresher, delete_brief, restarts):
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "bot.db"))
        try:
            clock = FakeClock(START)
            repo = RoutineRepo(store)
            seed_default_routines(repo, SimpleNamespace(**first), clock, env={})

            routines = _by_name(repo)
            assert set(routines) == {"Refresher pagi", "Brief pagi"}
            assert all(len(v) == 1 for v in routines.values())
            ref = routines["Refresher pagi"][0]
            brief = routines["Brief pagi"][0]
            h, m = map(int, first["study_refresher_time"].split(":"))
            assert ref.schedule.time == time(h, m)
            assert ref.status == ("active" if first["study_refresher_enabled"] else "paused")
            h, m = map(int, first["morning_brief_time"].split(":"))
            assert brief.schedule.time == time(h, m)
            assert brief.status == ("active" if first["morning_brief_enabled"] else "paused")
            snapshot = [(r.id, r.name, r.status, r.schedule, r.next_run_at) for r in repo.list_routines()]

            env = {
                "STUDY_REFRESHER_ENABLED": "x",
                "STUDY_REFRESHER_TIME": "01:01",
                "MORNING_BRIEF_ENABLED": "y",
                "MORNING_BRIEF_TIME": "02:02",
            }
            for _ in range(restarts):
                seed_default_routines(repo, SimpleNamespace(**later), clock, env=env)
            after = [(r.id, r.name, r.status, r.schedule, r.next_run_at) for r in repo.list_routines()]
            assert after == snapshot

            expected = {"Refresher pagi", "Brief pagi"}
            if delete_refresher:
                repo.delete_routine(ref.id)
                expected.discard("Refresher pagi")
            if delete_brief:
                repo.delete_routine(brief.id)
                expected.discard("Brief pagi")
            for _ in range(restarts):
                seed_default_routines(repo, SimpleNamespace(**later), clock, env=env)
            names = [r.name for r in repo.list_routines()]
            assert sorted(names) == sorted(expected)
        finally:
            store.close()


@hsettings(max_examples=40, deadline=None)
@given(
    first=_cfg,
    later=_cfg,
    delete_refresher=st.booleans(),
    delete_brief=st.booleans(),
    restarts=st.integers(1, 3),
)
def test_property_31_seeding_idempotent(first, later, delete_refresher, delete_brief, restarts):
    """**Validates: Requirements 17.5, 19.17, 19.18, 19.19**"""
    _check(first, later, delete_refresher, delete_brief, restarts)
