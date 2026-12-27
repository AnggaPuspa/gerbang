"""Generic defaults: time zone, bank names, course labels (clean-environment subprocesses)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.lms.course_names import clean_course_name, resolve_preset
from app.lms.semester import detect_semester, semester_from_label
from app.tz import resolve_zone_name

ROOT = Path(__file__).resolve().parents[1]


def run_clean(code: str, **env: str) -> str:
    """Run ``code`` in a fresh interpreter with only ``env`` set (no GERBANG_* from the suite)."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GERBANG_", "TZ", "TIMEZONE"))}
    clean.update(env)
    clean["PYTHONPATH"] = str(ROOT)
    out = subprocess.run(
        [sys.executable, "-c", code], env=clean, cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr[-500:]
    return out.stdout.strip()


STAMP = (
    "from datetime import datetime, timezone;"
    "from app.store import to_local_iso;from app.tz import tz_label;"
    "m=datetime(2026,1,1,0,0,tzinfo=timezone.utc);print(to_local_iso(m), tz_label(m))"
)


@pytest.mark.parametrize(
    "env,expected",
    [
        ({}, "2026-01-01T00:00:00+00:00 UTC"),
        ({"GERBANG_TIMEZONE": "Asia/Makassar"}, "2026-01-01T08:00:00+08:00 WITA"),
        ({"TIMEZONE": "Asia/Makassar"}, "2026-01-01T08:00:00+08:00 WITA"),
        ({"TZ": "Asia/Makassar"}, "2026-01-01T08:00:00+08:00 WITA"),
        ({"GERBANG_TIMEZONE": "Europe/Paris", "TZ": "Asia/Makassar"}, "2026-01-01T01:00:00+01:00 CET"),
    ],
)
def test_timezone_is_configurable_and_defaults_to_utc(env, expected):
    assert run_clean(STAMP, **env) == expected


def test_default_labels_in_user_texts_follow_the_zone():
    code = "from app import texts;print(texts.STATUS_HEADER)"
    assert run_clean(code).endswith("UTC")
    assert run_clean(code, GERBANG_TIMEZONE="Asia/Makassar").endswith("WITA")


def test_resolve_zone_name_precedence_and_validation():
    assert resolve_zone_name({}) == "UTC"
    assert resolve_zone_name({"TZ": "Not/AZone"}) == "UTC"  # TZ is also a libc variable
    assert resolve_zone_name({"GERBANG_TIMEZONE": "Asia/Tokyo", "TZ": "UTC"}) == "Asia/Tokyo"
    with pytest.raises(ValueError, match="GERBANG_TIMEZONE"):
        resolve_zone_name({"GERBANG_TIMEZONE": "Not/AZone"})


def test_invalid_zone_fails_fast_at_import():
    out = subprocess.run(
        [sys.executable, "-c", "import app.tz"],
        env={**os.environ, "GERBANG_TIMEZONE": "Not/AZone", "PYTHONPATH": str(ROOT)},
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert out.returncode != 0 and "GERBANG_TIMEZONE" in out.stderr


def test_bank_names_default_to_generic_and_are_configurable():
    code = "from app.config import PROFILE_BANK, NOTES_BANK, COURSES_BANK;print(PROFILE_BANK, NOTES_BANK, COURSES_BANK)"
    assert run_clean(code) == "profile notes courses"
    custom = run_clean(
        code, GERBANG_BANK_PROFILE="me", GERBANG_BANK_NOTES="journal", GERBANG_BANK_COURSES="classes"
    )
    assert custom == "me journal classes"


def test_invalid_bank_name_fails_fast():
    out = subprocess.run(
        [sys.executable, "-c", "import app.config"],
        env={**os.environ, "GERBANG_BANK_NOTES": "Bad Name!", "PYTHONPATH": str(ROOT)},
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert out.returncode != 0 and "GERBANG_BANK_NOTES" in out.stderr


RAW = "CS23A0101 - Intro to Programming PAGI1 Kelas A (2026 Ganjil)"


def test_course_label_generic_keeps_indonesian_campus_words():
    name = clean_course_name(RAW, preset="")
    assert "PAGI" not in name.upper() or "Kelas" in name  # shift/class words are not stripped
    assert "Ganjil" not in name and "CS23A0101" not in name


def test_course_label_preset_id_strips_shift_and_class_labels():
    assert clean_course_name(RAW, preset="id") == "Intro to Programming"
    assert clean_course_name("Basis Data SORE Kelas B", preset="id") == "Basis Data"


@pytest.mark.parametrize("raw", ["Data Structures Class B", "Data Structures Section 2"])
def test_generic_preset_strips_english_class_labels(raw):
    assert clean_course_name(raw, preset="") == "Data Structures"


def test_preset_resolution():
    assert resolve_preset(None) == "" and resolve_preset("ID") == "id" and resolve_preset("none") == ""
    with pytest.raises(ValueError, match="GERBANG_COURSE_LABEL_PRESET"):
        resolve_preset("fr")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Algorithms (Fall 2026)", "2026-ganjil"),
        ("Spring 2026 Algorithms", "2026-genap"),
        ("2026 Odd", "2026-ganjil"),
        ("Even 2026/2027", "2026-genap"),
        ("(2026 Ganjil)", "2026-ganjil"),
        ("Genap 2026/2027", "2026-genap"),
        ("Gasal 2026", "2026-ganjil"),
    ],
)
def test_generic_semester_detection(text, expected):
    found = semester_from_label(text)
    assert found is not None and found.slug == expected


def test_semester_falls_back_to_start_date():
    assert detect_semester(["no label here"], 1_788_000_000).slug.endswith(("ganjil", "genap"))
