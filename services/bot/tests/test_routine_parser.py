"""Property tests for the routine parser (Properties 23 and 24)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from hypothesis import given, settings, strategies as st

from app.routines.model import validate_routine
from app.routines.parser import (
    Draft,
    NeedsHelp,
    PastTime,
    UnknownBank,
    parse_routine_text,
    parse_router_reply,
)

NOW = datetime(2025, 6, 4, 10, 0, tzinfo=timezone.utc)
TZ = "Asia/Makassar"

bank_ids = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=12
)
banks_st = st.lists(bank_ids, max_size=5, unique=True)

_FRAGMENTS = [
    "ingatkan", "jam 7", "jam 19.30", "07:30", "25:99", "setiap hari", "tiap senin",
    "senin-jumat", "hari kerja", "besok", "lusa", "5 mei", "31 feb 2025", "sekali",
    "dari bank", "dari semua bank", "dari", "WIB", "WIT", "Asia/Jakarta", "Mars/Nowhere",
    "refresher", "brief sistem", "minum obat", "dan", ",", "malam", "pagi", "\u0000",
    "ðŸ™‚", "`", "  ",
]
texts_st = st.one_of(
    st.text(max_size=300),
    st.lists(st.one_of(st.sampled_from(_FRAGMENTS), st.text(max_size=8)), max_size=12).map(" ".join),
)

json_leaf = st.one_of(
    st.none(), st.booleans(), st.integers(-5, 30), st.text(max_size=12),
)
json_st = st.recursive(
    json_leaf,
    lambda c: st.one_of(st.lists(c, max_size=4), st.dictionaries(st.text(max_size=8), c, max_size=4)),
    max_leaves=10,
)
reply_dict = st.fixed_dictionaries(
    {},
    optional={
        "kind": st.one_of(st.sampled_from(["reminder", "memory", "study", "brief", "x"]), json_leaf),
        "name": json_leaf,
        "purpose": json_leaf,
        "banks": st.one_of(st.sampled_from(["all"]), st.lists(json_leaf, max_size=3), json_leaf),
        "schedule": st.one_of(
            json_leaf,
            st.fixed_dictionaries(
                {},
                optional={
                    "kind": st.one_of(st.sampled_from(["once", "daily", "weekly", "monthly"]), json_leaf),
                    "time": st.one_of(st.sampled_from(["07:30", "24:00", "7:5", "23:59"]), json_leaf),
                    "date": st.one_of(st.sampled_from(["2030-01-01", "2020-01-01", "2025-02-30"]), json_leaf),
                    "weekdays": st.one_of(st.lists(st.integers(-2, 9), max_size=8), json_leaf),
                    "tz": st.one_of(st.sampled_from(["Asia/Jakarta", "Nope/Zone"]), json_leaf),
                },
            ),
        ),
    },
)


def _assert_valid(result, banks):
    assert isinstance(result, (Draft, PastTime, UnknownBank, NeedsHelp))
    if isinstance(result, Draft):
        assert not validate_routine(
            result.name, result.kind, result.spec, result.purpose, result.scope, banks
        )


@settings(max_examples=300, deadline=None)
@given(text=texts_st, banks=banks_st)
def test_parser_total_and_drafts_valid(text, banks):
    """**Validates: Requirements 9.9, 10.1**"""
    _assert_valid(parse_routine_text(text, NOW, TZ, banks), banks)


@settings(max_examples=100, deadline=None)
@given(text=texts_st, banks=banks_st)
def test_parser_never_raises_on_odd_arguments(text, banks):
    """**Validates: Requirements 10.1**"""
    assert isinstance(parse_routine_text(text, NOW, "Not/AZone", banks), (Draft, PastTime, UnknownBank, NeedsHelp))
    assert isinstance(parse_routine_text(text, datetime(2025, 6, 4, 10, 0), TZ, banks), (Draft, PastTime, UnknownBank, NeedsHelp))
    assert isinstance(parse_routine_text(None, NOW, TZ, banks), NeedsHelp)  # type: ignore[arg-type]


@settings(max_examples=200, deadline=None)
@given(
    words=st.lists(st.sampled_from(["ingatkan", "minum", "obat", "dari", "bank", "dan", "kopi", "rapat"]), max_size=8),
    banks=banks_st,
)
def test_no_time_means_needs_help(words, banks):
    """**Validates: Requirements 10.7**"""
    assert parse_routine_text(" ".join(words), NOW, TZ, banks) == NeedsHelp()


@settings(max_examples=100, deadline=None)
@given(
    hour=st.integers(0, 23),
    minute=st.integers(0, 59),
    words=st.lists(st.sampled_from(["ingatkan", "minum", "obat", "kopi", "rapat"]), min_size=1, max_size=5),
)
def test_time_without_repeat_pattern_means_needs_help(hour, minute, words):
    """**Validates: Requirements 10.7**"""
    text = f"{' '.join(words)} {hour:02d}:{minute:02d}"
    assert parse_routine_text(text, NOW, TZ, []) == NeedsHelp()


@settings(max_examples=300, deadline=None)
@given(payload=st.one_of(reply_dict, json_st), banks=banks_st)
def test_router_reply_never_raises_and_drafts_valid(payload, banks):
    """**Validates: Requirements 10.10**"""
    _assert_valid(parse_router_reply(json.dumps(payload), NOW, TZ, banks), banks)


@settings(max_examples=100, deadline=None)
@given(raw=st.one_of(st.text(max_size=200), st.none(), st.integers(), st.binary(max_size=20)), banks=banks_st)
def test_router_non_json_is_needs_help(raw, banks):
    """**Validates: Requirements 10.10**"""
    result = parse_router_reply(raw, NOW, TZ, banks)
    _assert_valid(result, banks)
    if not isinstance(raw, str) or "{" not in raw:
        assert result == NeedsHelp()


def _reply(**over):
    sched = {"kind": "daily", "time": "07:30", "tz": "Asia/Jakarta"}
    sched.update(over.pop("schedule", {}))
    base = {"kind": "reminder", "name": "Minum obat", "purpose": "minum obat", "schedule": sched}
    base.update(over)
    return json.dumps(base)


def test_valid_router_reply_gives_valid_draft():
    result = parse_router_reply(_reply(), NOW, TZ, [])
    assert isinstance(result, Draft)
    assert result.spec.kind == "daily"
    assert (result.spec.time.hour, result.spec.time.minute) == (7, 30)
    _assert_valid(result, [])


def test_invalid_router_replies_are_needs_help():
    for raw in [
        '{"error": "unparseable"}',
        _reply(kind="bogus"),
        _reply(schedule={"time": "25:00"}),
        _reply(schedule={"kind": "weekly", "weekdays": [7]}),
        _reply(schedule={"kind": "weekly", "weekdays": []}),
        _reply(schedule={"tz": "Nope/Zone"}),
        _reply(schedule={"kind": "monthly"}),
        _reply(kind="memory", banks=["missing"]),
        _reply(purpose=""),
    ]:
        assert parse_router_reply(raw, NOW, TZ, ["a"]) == NeedsHelp(), raw


# --- Property 24: parser semantics ------------------------------------------

from datetime import date, time, timedelta  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from app.routines.model import BankScope, ScheduleSpec  # noqa: E402

ZONE_TOKENS = {"WIB": "Asia/Jakarta", "WITA": "Asia/Makassar", "WIT": "Asia/Jayapura", None: "Asia/Makassar"}
zone_token_st = st.sampled_from(list(ZONE_TOKENS))
instants_st = st.datetimes(
    min_value=datetime(2024, 1, 1), max_value=datetime(2027, 12, 31)
).map(lambda d: d.replace(tzinfo=timezone.utc))


@settings(max_examples=200, deadline=None)
@given(hour=st.integers(0, 23), minute=st.integers(0, 59), token=zone_token_st, now=instants_st)
def test_zone_token_maps_to_iana_zone(hour, minute, token, now):
    """**Validates: Requirements 10.2, 10.4**"""
    text = f"tiap hari jam {hour:02d}:{minute:02d} {token or ''} ingatkan minum obat"
    result = parse_routine_text(text, now, "Asia/Makassar", [])
    assert isinstance(result, Draft)
    assert result.spec == ScheduleSpec("daily", ZONE_TOKENS[token], time(hour, minute))


_OFFSETS = {"hari ini": 0, "besok": 1, "lusa": 2}


@settings(max_examples=300, deadline=None)
@given(
    word=st.sampled_from(list(_OFFSETS)),
    hour=st.integers(0, 23),
    minute=st.integers(0, 59),
    token=zone_token_st,
    now=instants_st,
)
def test_relative_day_resolves_in_zone_and_past_is_rejected(word, hour, minute, token, now):
    """**Validates: Requirements 10.2, 10.4, 10.5, 10.6**"""
    tz = ZONE_TOKENS[token]
    text = f"{word} jam {hour:02d}:{minute:02d} {token or ''} ingatkan cek deployment"
    result = parse_routine_text(text, now, "Asia/Makassar", [])
    zone = ZoneInfo(tz)
    target = now.astimezone(zone).date() + timedelta(days=_OFFSETS[word])
    wall = datetime(target.year, target.month, target.day, hour, minute, tzinfo=zone)
    if wall.astimezone(timezone.utc) <= now:
        assert result == PastTime()
    else:
        assert isinstance(result, Draft)
        assert result.spec == ScheduleSpec("once", tz, time(hour, minute), date=target)


def test_besok_across_midnight_in_wib_wita_wit():
    """**Validates: Requirements 10.4, 10.5**"""
    # 16:30 UTC is 23:30 on 4 Jun in WIB, 00:30 on 5 Jun in WITA, 01:30 on 5 Jun in WIT.
    now = datetime(2025, 6, 4, 16, 30, tzinfo=timezone.utc)
    for token, tz, expected in [
        ("WIB", "Asia/Jakarta", date(2025, 6, 5)),
        ("WITA", "Asia/Makassar", date(2025, 6, 6)),
        ("WIT", "Asia/Jayapura", date(2025, 6, 6)),
    ]:
        result = parse_routine_text(f"besok jam 09:30 {token} ingatkan cek deployment", now, "Asia/Makassar", [])
        assert isinstance(result, Draft), token
        assert result.spec == ScheduleSpec("once", tz, time(9, 30), date=expected), token
    # 17:30 UTC: WIB has also crossed midnight (00:30 on 5 Jun), so besok is 6 Jun.
    now = datetime(2025, 6, 4, 17, 30, tzinfo=timezone.utc)
    result = parse_routine_text("besok jam 09:30 WIB ingatkan cek deployment", now, "Asia/Makassar", [])
    assert isinstance(result, Draft)
    assert result.spec.date == date(2025, 6, 6)


def test_prd_sentences_parse_to_intended_drafts():
    """**Validates: Requirements 10.3**"""
    banks = ["personal", "quiz-gamma", "other"]
    d1 = parse_routine_text(
        "tiap hari jam 08:00 WITA kasih briefing proyek aktif dari personal dan quiz-gamma", NOW, TZ, banks
    )
    assert isinstance(d1, Draft)
    assert d1.kind == "memory"
    assert d1.spec == ScheduleSpec("daily", "Asia/Makassar", time(8, 0))
    assert d1.scope == BankScope("list", ("personal", "quiz-gamma"))

    d2 = parse_routine_text("tiap Minggu jam 20:00 buat evaluasi mingguan dari semua bank", NOW, TZ, banks)
    assert isinstance(d2, Draft)
    assert d2.kind == "memory"
    assert d2.spec == ScheduleSpec("weekly", "Asia/Makassar", time(20, 0), weekdays=frozenset({6}))
    assert d2.scope == BankScope("all")

    d3 = parse_routine_text("besok jam 09:30 ingatkan cek deployment", NOW, TZ, banks)
    assert isinstance(d3, Draft)
    assert d3.kind == "reminder"
    assert d3.spec == ScheduleSpec("once", "Asia/Makassar", time(9, 30), date=date(2025, 6, 5))
    assert d3.scope == BankScope("none")


unknown_name_st = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=12).map(
    lambda s: "zz" + s
)


@settings(max_examples=100, deadline=None)
@given(name=unknown_name_st, banks=banks_st)
def test_unknown_bank_is_named(name, banks):
    """**Validates: Requirements 10.8**"""
    result = parse_routine_text(f"tiap hari jam 08:00 catat ide dari bank {name}", NOW, TZ, banks)
    if name in banks:
        assert isinstance(result, Draft)
    else:
        assert result == UnknownBank(name)


@settings(max_examples=100, deadline=None)
@given(
    words=st.lists(st.sampled_from(["catat", "rangkum", "proyek", "aktif", "evaluasi", "mingguan"]), min_size=1, max_size=5),
    banks=banks_st,
)
def test_memory_without_bank_phrase_has_scope_all(words, banks):
    """**Validates: Requirements 10.9, 10.14**"""
    result = parse_routine_text(f"tiap hari jam 08:00 {' '.join(words)}", NOW, TZ, banks)
    assert isinstance(result, Draft)
    assert result.kind == "memory"
    assert result.scope == BankScope("all")


@settings(max_examples=100, deadline=None)
@given(
    prefix=st.sampled_from(["", "catat", "tolong"]),
    suffix=st.sampled_from(["", "proyek", "sistem baru"]),
)
def test_refresher_and_brief_sistem_select_kind(prefix, suffix):
    """**Validates: Requirements 10.13, 10.14**"""
    refresher = parse_routine_text(f"tiap hari jam 08:00 {prefix} refresher {suffix}", NOW, TZ, [])
    assert isinstance(refresher, Draft) and refresher.kind == "study"
    brief = parse_routine_text(f"tiap hari jam 08:00 {prefix} brief sistem {suffix}", NOW, TZ, [])
    assert isinstance(brief, Draft) and brief.kind == "brief"
    briefing = parse_routine_text(f"tiap hari jam 08:00 {prefix} briefing {suffix}", NOW, TZ, [])
    assert isinstance(briefing, Draft) and briefing.kind in ("reminder", "memory")
    other = parse_routine_text(f"tiap hari jam 08:00 {prefix} refreshers {suffix}", NOW, TZ, [])
    assert isinstance(other, Draft) and other.kind != "study"
