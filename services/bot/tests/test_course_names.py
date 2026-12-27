"""Course name cleaning, semester detection and the folder plan (all pure)."""
from datetime import datetime, timezone

import pytest

from app.lms.course_names import clean_course_name, normalize_course
from app.lms.course_plan import folder_paths, plan_courses, semester_paths
from app.lms.models import Course
from app.lms.semester import (
    Semester,
    current_semester,
    detect_semester,
    semester_from_code,
    semester_from_date,
    semester_from_label,
)

NOW = datetime(2026, 9, 1, tzinfo=timezone.utc)


def ts(y, m, d=15):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp())


@pytest.mark.parametrize(
    "raw, clean",
    [
        ("Entrepreneur PAGI1", "Entrepreneur"),
        ("Entrepreneur SORE2", "Entrepreneur"),
        ("Entrepreneur MALAM1", "Entrepreneur"),
        ("Entrepreneur pagi 1", "Entrepreneur"),
        ("Kelas PAGI1 Entrepreneur", "Entrepreneur"),
        ("Entrepreneur Kelas PAGI1", "Entrepreneur"),
        ("Entrepreneur Kelas A", "Entrepreneur"),
        ("Kelas B Data Mining", "Data Mining"),
        ("Data Mining (Kelas Karyawan)", "Data Mining"),
        ("Data Mining [PAGI1]", "Data Mining"),
        ("Big Data - Reguler", "Big Data"),
        ("Pemrograman Mobile - A", "Pemrograman Mobile"),
        ("Pemrograman Mobile (A)", "Pemrograman Mobile"),
        ("Pemrograman Web Lanjutan B2", "Pemrograman Web Lanjutan"),
        ("CS23A0101 - Entrepreneur PAGI1 (2026 Ganjil)", "Entrepreneur"),
        ("CS23A0101 Entrepreneur 20261 Kelas SORE1", "Entrepreneur"),
        ("Entrepreneur 2024/2025 Ganjil", "Entrepreneur"),
        ("Entrepreneur Genap 2026/2027", "Entrepreneur"),
        ("Entrepreneur (2026 Genap) PAGI1", "Entrepreneur"),
        ("ENTREPRENEUR PAGI1", "Entrepreneur"),
        ("entrepreneur   sore1", "entrepreneur"),
        ("Étude de Café PAGI 2", "Étude de Café"),
        # numbers and numerals that belong to the name stay
        ("Algoritma dan Pemrograman 2", "Algoritma dan Pemrograman 2"),
        ("Algoritma dan Pemrograman 2 PAGI1", "Algoritma dan Pemrograman 2"),
        ("Basis Data II", "Basis Data II"),
        ("Basis Data II SORE1", "Basis Data II"),
        ("Pemrograman Web Lanjut", "Pemrograman Web Lanjut"),
        ("Bahasa Inggris 1 Reguler", "Bahasa Inggris 1"),
        ("Struktur Data A", "Struktur Data A"),  # a lone letter without digit is not a class code
    ],
)
def test_clean_course_name_matrix(raw, clean):
    assert clean_course_name(raw) == clean


@pytest.mark.parametrize("raw", ["", "   ", "???", None, 12345, "Pagi", "CS23A0101", "(2026 Ganjil)", "Kelas PAGI1"])
def test_unusable_names_give_empty_clean_name_and_never_raise(raw):
    assert clean_course_name(raw) == ""
    info = normalize_course(raw)
    assert info.slug == "" or info.clean_name


def test_cleaning_is_idempotent_and_slug_is_stable_across_class_labels():
    variants = ["Data Mining PAGI1", "Kelas SORE2 Data Mining", "CS23A0200 - Data Mining (2026 Ganjil)", "data mining"]
    slugs = {normalize_course(v).slug for v in variants}
    assert slugs == {"data-mining"}
    for v in variants:
        once = clean_course_name(v)
        assert clean_course_name(once) == once


def test_normalize_course_returns_name_slug_code_semester():
    info = normalize_course("CS23A0101 - Entrepreneur PAGI1 (2026 Ganjil)", "CS23A0101")
    assert (info.clean_name, info.slug, info.code) == ("Entrepreneur", "entrepreneur", "cs23a0101")
    assert info.semester == Semester(2026, "ganjil") and info.semester.slug == "2026-ganjil"


def test_falls_back_to_shortname_when_fullname_is_only_a_label():
    info = normalize_course("Kelas PAGI1", "Kewirausahaan")
    assert info.clean_name == "Kewirausahaan" and info.slug == "kewirausahaan"


def test_slug_is_ascii_kebab_case():
    assert normalize_course("Étude   de Café (Kelas A)").slug == "etude-de-cafe"


# ------------------------------------------------------------------ semester
@pytest.mark.parametrize(
    "text, slug",
    [
        ("Entrepreneur (2026 Ganjil)", "2026-ganjil"),
        ("Entrepreneur (2026 Genap)", "2026-genap"),
        ("2026 GANJIL", "2026-ganjil"),
        ("Ganjil 2026/2027", "2026-ganjil"),
        ("2026/2027 Genap", "2026-genap"),
        ("TA 2026/2027 Gasal", "2026-ganjil"),
        ("2026-2027 Genap", "2026-genap"),
        ("2026/27 Genap", "2026-genap"),
        ("Semester Gasal 2025", "2025-ganjil"),
    ],
)
def test_semester_from_labels(text, slug):
    assert semester_from_label(text).slug == slug


@pytest.mark.parametrize(
    "text, slug",
    [("CS23A0101-20261", "2026-ganjil"), ("20262", "2026-genap"), ("Sistem Operasi 20252", "2025-genap")],
)
def test_semester_from_period_codes(text, slug):
    assert semester_from_code(text).slug == slug


@pytest.mark.parametrize("text", ["20263", "202611", "2026", "CS23A0101", "", "Kelas 12345", "19991", "21001"])
def test_codes_and_labels_that_are_not_a_semester(text):
    assert semester_from_code(text) is None
    assert semester_from_label(text) is None


def test_label_wins_over_code_and_code_wins_over_startdate():
    assert detect_semester(["Matkul 20251 (2026 Genap)"], ts(2024, 9)).slug == "2026-genap"
    assert detect_semester(["Matkul 20261"], ts(2024, 9)).slug == "2026-ganjil"
    assert detect_semester(["Matkul"], ts(2026, 9)).slug == "2026-ganjil"


@pytest.mark.parametrize(
    "when, slug",
    [
        (ts(2026, 8, 1), "2026-ganjil"),
        (ts(2026, 12, 31), "2026-ganjil"),
        (ts(2027, 1, 10), "2026-ganjil"),  # January is still the odd semester of the academic year
        (ts(2027, 2, 1), "2026-genap"),
        (ts(2027, 7, 31), "2026-genap"),
    ],
)
def test_semester_from_start_date_uses_academic_year(when, slug):
    assert semester_from_date(when).slug == slug


@pytest.mark.parametrize("bad", [None, 0, -5, "x", 10**20, float("nan")])
def test_bad_start_dates_are_ignored(bad):
    assert semester_from_date(bad) is None


def test_current_semester_is_majority_then_latest_then_clock():
    a, b = Semester(2026, "ganjil"), Semester(2026, "genap")
    assert current_semester([a, a, b, None]) == a
    assert current_semester([a, b]) == b  # tie goes to the latest
    assert current_semester([None, None], NOW) == Semester(2026, "ganjil")
    assert current_semester([None], None) is None


# -------------------------------------------------------------------- plan
def course(i, full, short="", **kw):
    return Course(i, short or f"C{i}", full, **kw)


def test_plan_builds_semester_paths_and_shares_folder_between_classes():
    plans = plan_courses(
        [
            course(1, "Data Mining PAGI1 (2026 Ganjil)"),
            course(2, "Data Mining SORE1 (2026 Ganjil)"),
            course(3, "Big Data (2026 Ganjil)"),
        ],
        NOW,
    )
    assert folder_paths(plans) == [
        "courses/2026-ganjil/big-data", "courses/2026-ganjil/data-mining"
    ]
    assert semester_paths(plans) == ["courses/2026-ganjil"]


def test_course_without_semester_joins_the_majority_semester():
    plans = plan_courses(
        [course(1, "Big Data (2026 Ganjil)"), course(2, "Data Mining (2026 Ganjil)"), course(3, "Jaringan Komputer")],
        NOW,
    )
    assert {p.path for p in plans if p.slug == "jaringan-komputer"} == {"courses/2026-ganjil/jaringan-komputer"}
    assert [p.detected for p in plans] == [True, True, False]


def test_no_semester_anywhere_uses_clock_and_start_dates_are_read_from_the_course():
    plans = plan_courses([course(1, "Big Data"), course(2, "Data Mining", startdate=ts(2027, 3))], NOW)
    by = {p.slug: p for p in plans}
    assert by["data-mining"].semester == "2026-genap" and by["big-data"].semester == "2026-genap"
    assert plan_courses([course(1, "Big Data")], None)[0].semester == "tanpa-semester"


def test_semester_hints_from_idnumber_and_category():
    plans = plan_courses(
        [course(1, "Big Data", idnumber="CS23A0300-20262"), course(2, "Data Mining", category="2027 Ganjil")],
        NOW,
    )
    assert {p.slug: p.semester for p in plans} == {"big-data": "2026-genap", "data-mining": "2027-ganjil"}


def test_plan_skips_unusable_courses_and_tolerates_odd_objects():
    class Odd:
        fullname = None
        shortname = 5

    plans = plan_courses([Odd(), object(), course(1, "Kelas PAGI1", short="Pagi"), course(2, "Big Data (2026 Ganjil)")], NOW)
    assert [p.slug for p in plans] == ["big-data"]


def test_mixed_labelled_and_unlabelled_courses_share_one_semester_folder():
    # A calendar-year start date (March 2026) would say "2025-genap" on its own; the labelled
    # courses decide, so one real semester never splits into two folders.
    plans = plan_courses(
        [course(1, "Big Data (2026 Genap)"), course(2, "Data Mining (2026 Genap)"),
         course(3, "Jaringan Komputer", startdate=ts(2026, 3, 1))],
        NOW,
    )
    assert {p.semester for p in plans} == {"2026-genap"}


def test_start_date_is_used_only_when_no_course_has_a_label():
    plans = plan_courses([course(1, "Big Data", startdate=ts(2026, 9, 1)), course(2, "Data Mining")], NOW)
    assert {p.semester for p in plans} == {"2026-ganjil"}
