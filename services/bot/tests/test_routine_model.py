"""Property tests for the routine model (Requirements 9.x)."""
from __future__ import annotations

from datetime import date, time

from hypothesis import given, settings, strategies as st

from app.routines.model import (
    NAME_MAX_LEN,
    PURPOSE_MAX_LEN,
    BankScope,
    ScheduleSpec,
    validate_routine,
)

KNOWN_BANKS = ("bank-a", "bank-b", "bank-c")
_BANK_POOL = KNOWN_BANKS + ("unknown-1", "")

_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), max_size=8
)


@st.composite
def st_schedule(draw):
    kind = draw(st.sampled_from(["once", "daily", "weekly"]))
    weekdays = (
        frozenset(draw(st.sets(st.integers(0, 6), max_size=7)))
        if kind == "weekly"
        else frozenset()
    )
    return ScheduleSpec(
        kind=kind,
        tz="Asia/Makassar",
        time=time(draw(st.integers(0, 23)), draw(st.integers(0, 59))),
        date=date(2030, 1, 1) if kind == "once" else None,
        weekdays=weekdays,
    )


@st.composite
def st_scope(draw):
    kind = draw(st.sampled_from(["all", "list", "none"]))
    if kind == "list":
        banks = tuple(draw(st.lists(st.sampled_from(_BANK_POOL), max_size=4)))
    else:
        banks = ()
    return BankScope(kind=kind, banks=banks)


@st.composite
def st_routine(draw):
    """A (name, kind, schedule, purpose, scope) combination, valid or not."""
    name_len = draw(st.sampled_from([0, 1, 30, NAME_MAX_LEN, NAME_MAX_LEN + 1]))
    name = draw(st.text(alphabet="abc xyz", min_size=name_len, max_size=name_len))
    kind = draw(st.sampled_from(["reminder", "memory", "study", "brief"]))
    purpose_len = draw(
        st.sampled_from([0, 1, 50, PURPOSE_MAX_LEN, PURPOSE_MAX_LEN + 1])
    )
    purpose = draw(st.text(alphabet="ab ", min_size=purpose_len, max_size=purpose_len))
    if draw(st.booleans()):
        purpose = draw(st.sampled_from(["", "minum obat", "   "]))
    return name, kind, draw(st_schedule()), purpose, draw(st_scope())


def _expected_valid(name, kind, schedule, purpose, scope) -> bool:
    if not (1 <= len(name) <= NAME_MAX_LEN) or len(purpose) > PURPOSE_MAX_LEN:
        return False
    if schedule.kind == "weekly" and not schedule.weekdays:
        return False
    if kind == "reminder":
        return scope.kind == "none" and bool(purpose.strip())
    if kind == "memory":
        if not purpose.strip():
            return False
        if scope.kind == "all":
            return True
        return (
            scope.kind == "list"
            and len(scope.banks) >= 1
            and all(b in KNOWN_BANKS for b in scope.banks)
        )
    return purpose == "" and scope.kind == "none"  # study, brief


# Feature: daily-capture-routines-natural-ask, Property 19: Routine validation matches the rules
@settings(max_examples=300, deadline=None)
@given(st_routine())
def test_property_19_validation_matches_rules(routine):
    """**Validates: Requirements 9.1, 9.3, 9.4, 9.5, 9.10**"""
    name, kind, schedule, purpose, scope = routine
    problems = validate_routine(
        name, kind, schedule, purpose, scope, known_banks=KNOWN_BANKS
    )
    assert (problems == []) == _expected_valid(name, kind, schedule, purpose, scope)


@st.composite
def st_valid_routine(draw):
    """Build a valid routine directly (no filtering)."""
    name = draw(st.text(alphabet="abc xyz", min_size=1, max_size=NAME_MAX_LEN))
    kind = draw(st.sampled_from(["reminder", "memory", "study", "brief"]))
    schedule = draw(st_schedule())
    if schedule.kind == "weekly" and not schedule.weekdays:
        schedule = ScheduleSpec(
            kind="weekly",
            tz=schedule.tz,
            time=schedule.time,
            date=None,
            weekdays=frozenset(draw(st.sets(st.integers(0, 6), min_size=1))),
        )
    purpose_text = st.text(alphabet="ab", min_size=1, max_size=PURPOSE_MAX_LEN)
    if kind == "reminder":
        purpose, scope = draw(purpose_text), BankScope(kind="none", banks=())
    elif kind == "memory":
        purpose = draw(purpose_text)
        if draw(st.booleans()):
            scope = BankScope(kind="all", banks=())
        else:
            banks = tuple(
                draw(st.lists(st.sampled_from(KNOWN_BANKS), min_size=1, max_size=3))
            )
            scope = BankScope(kind="list", banks=banks)
    else:
        purpose, scope = "", BankScope(kind="none", banks=())
    return name, kind, schedule, purpose, scope


# Feature: daily-capture-routines-natural-ask, Property 20: Stored routines round trip
@settings(max_examples=100, deadline=None)
@given(st_valid_routine())
def test_property_20_stored_routines_round_trip(routine):
    """**Validates: Requirements 9.2, 9.8**"""
    import os
    import tempfile
    from datetime import datetime, timezone

    from app.routines.repo import RoutineRepo
    from app.store import Store

    name, kind, schedule, purpose, scope = routine
    now = datetime(2029, 12, 1, 8, 0, tzinfo=timezone.utc)
    next_run = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "bot.db")
        store = Store(path)
        try:
            repo = RoutineRepo(store, next_occurrence=lambda spec, after: next_run)
            created = repo.create_routine(name, kind, schedule, purpose, scope, now)
            assert repo.get_routine(created.id) == created
        finally:
            store.close()
        reopened = Store(path)
        try:
            repo2 = RoutineRepo(reopened, next_occurrence=lambda spec, after: next_run)
            loaded = repo2.get_routine(created.id)
            assert loaded == created
            assert (loaded.name, loaded.kind, loaded.schedule, loaded.purpose, loaded.scope) == (
                name, kind, schedule, purpose, scope,
            )
        finally:
            reopened.close()


# Feature: daily-capture-routines-natural-ask, Property 21: Routine ids are never reused and the limit holds
@settings(max_examples=100, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["create", "create", "create", "delete", "complete"]),
            st.integers(0, 1000),
        ),
        max_size=70,
    )
)
def test_property_21_ids_never_reused_and_limit_holds(ops):
    """**Validates: Requirements 9.1, 9.7**"""
    import os
    import tempfile
    from datetime import datetime, timezone

    from app.routines.model import MAX_ROUTINES
    from app.routines.repo import RoutineLimitError, RoutineRepo
    from app.store import Store

    now = datetime(2029, 12, 1, 8, 0, tzinfo=timezone.utc)
    next_run = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
    schedule = ScheduleSpec(
        kind="once", tz="Asia/Makassar", time=time(8, 0), date=date(2030, 1, 1)
    )
    scope = BankScope(kind="none", banks=())
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "bot.db"))
        try:
            repo = RoutineRepo(store, next_occurrence=lambda spec, after: next_run)
            max_issued = 0
            for op, pick in ops:
                routines = repo.list_routines()
                open_ids = [r.id for r in routines if r.status != "done"]
                if op == "create":
                    if len(open_ids) >= MAX_ROUTINES:
                        try:
                            repo.create_routine("r", "reminder", schedule, "minum", scope, now)
                        except RoutineLimitError:
                            pass
                        else:
                            raise AssertionError("the 21st create must be refused")
                    else:
                        created = repo.create_routine(
                            "r", "reminder", schedule, "minum", scope, now
                        )
                        assert created.id > max_issued
                        max_issued = created.id
                elif routines:
                    target = routines[pick % len(routines)]
                    if op == "delete":
                        assert repo.delete_routine(target.id)
                    elif target.status != "done":
                        repo.update_routine(
                            target.id, now, status="done", next_run_at=None
                        )
                assert repo.count_open() <= MAX_ROUTINES
        finally:
            store.close()
