"""Property tests for new/changed numeric settings (capture + follow-up idle)."""
from __future__ import annotations

from hypothesis import given, settings as hsettings, strategies as st

import pytest

from app.config import ConfigError, Settings

BASE_ENV = {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_ALLOWED_USER_ID": "42"}

# variable -> (attribute, minimum, maximum, default)
NUMERIC = {
    "FOLLOWUP_IDLE_MINUTES": ("followup_idle_minutes", 1, 240, 15),
    "CAPTURE_AUDIO_MAX_SECONDS": ("capture_audio_max_seconds", 1, 3600, 600),
    "CAPTURE_AUDIO_MAX_BYTES": ("capture_audio_max_bytes", 1, 20_971_520, 10_485_760),
    "CAPTURE_IMAGE_MAX_BYTES": ("capture_image_max_bytes", 1, 20_971_520, 5_242_880),
    "CAPTURE_LINK_MAX_BYTES": ("capture_link_max_bytes", 1, 8_388_608, 2_097_152),
    "CAPTURE_LINK_MAX_CHARS": ("capture_link_max_chars", 500, 100_000, 8000),
    "CAPTURE_CONCURRENCY": ("capture_concurrency", 1, 4, 2),
}


@st.composite
def _in_range(draw):
    name = draw(st.sampled_from(sorted(NUMERIC)))
    _, lo, hi, _ = NUMERIC[name]
    return name, draw(st.integers(min_value=lo, max_value=hi))


@st.composite
def _invalid(draw):
    name = draw(st.sampled_from(sorted(NUMERIC)))
    _, lo, hi, _ = NUMERIC[name]
    kind = draw(st.sampled_from(["below", "above", "text"]))
    if kind == "below":
        # Negative so the value (with its "-") cannot collide with the bound
        # digits that the message legitimately reports.
        value = str(draw(st.integers(max_value=-1, min_value=-(10**9))))
    elif kind == "above":
        value = str(draw(st.integers(min_value=hi + 1, max_value=10**12)))
    else:
        # Non-integer strings with a distinctive marker so absence is checkable.
        value = "zz" + draw(st.text(alphabet="abcxyz!?#", min_size=3, max_size=10))
    return name, value


# Feature: daily-capture-routines-natural-ask, Property 5: Settings validation names the variable and never the value
# **Validates: Requirements 28.1, 28.2, 28.5, 31.1, 31.8**
@hsettings(max_examples=100, deadline=None)
@given(_in_range())
def test_in_range_value_is_accepted_as_given(case):
    name, value = case
    attr = NUMERIC[name][0]
    s = Settings.from_env({**BASE_ENV, name: str(value)})
    assert getattr(s, attr) == value


# Feature: daily-capture-routines-natural-ask, Property 5: Settings validation names the variable and never the value
# **Validates: Requirements 28.1, 28.2, 28.5, 31.1, 31.8**
@pytest.mark.parametrize("name", sorted(NUMERIC))
def test_unset_variable_yields_default(name):
    attr, _, _, default = NUMERIC[name]
    assert getattr(Settings.from_env(dict(BASE_ENV)), attr) == default


# Feature: daily-capture-routines-natural-ask, Property 5: Settings validation names the variable and never the value
# **Validates: Requirements 28.1, 28.2, 28.5, 31.1, 31.8**
@hsettings(max_examples=100, deadline=None)
@given(_invalid())
def test_invalid_value_names_variable_not_value(case):
    name, value = case
    with pytest.raises(ConfigError) as info:
        Settings.from_env({**BASE_ENV, name: value})
    text = str(info.value)
    assert name in text
    assert value.strip() not in text
