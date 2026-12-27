"""Course matching: positive and negative sets, look-alike pairs, ambiguity, thresholds."""
import pytest

from app.lms.models import Course
from app.uploads import course_match
from app.uploads.course_match import MARGIN, MIN_SCORE, decide, match_course, word_score
from app.uploads.folder_choice import refs_for_courses, route

NAMES = [
    "Pemrograman Mobile", "Pemrograman Web Lanjutan", "Big Data", "Data Mining", "Entrepreneur",
    "Basis Data", "Jaringan Komputer", "Kecerdasan Buatan", "Pemrograman Berorientasi Objek Lanjut",
]


def refs(names=NAMES, suffix=" PAGI1 (2026 Ganjil)"):
    return refs_for_courses([Course(i + 1, f"C{i}", n + suffix) for i, n in enumerate(names)])


def slug_of(text, courses):
    found = match_course(text, courses)
    return found[0].slug if found else None


R = refs()


@pytest.mark.parametrize(
    "text, slug",
    [
        ("tugas Pemrograman Mobile minggu 3", "pemrograman-mobile"),
        ("laporan pemrograman-mobile.pdf", "pemrograman-mobile"),
        ("pemrogramanmobile", "pemrograman-mobile"),
        ("Pemrograman Web Lanjutan UTS", "pemrograman-web-lanjutan"),
        ("pemrograman_web_lanjutan_uts.pdf", "pemrograman-web-lanjutan"),
        ("Big Data tugas 1", "big-data"),
        ("bigdata-tugas.pdf", "big-data"),
        ("big-data", "big-data"),
        ("laporan Data Mining", "data-mining"),
        ("datamining", "data-mining"),
        ("data-mining-uas.pdf", "data-mining"),
        ("data minning", "data-mining"),
        ("entreprenour", "entrepreneur"),
        ("entrepreneur", "entrepreneur"),
        ("entrepr", "entrepreneur"),
        ("entre", "entrepreneur"),
        ("jaringan komputer", "jaringan-komputer"),
        ("jaringankomputer", "jaringan-komputer"),
        ("kecerdasan buatan", "kecerdasan-buatan"),
        ("kecerdasan buatn", "kecerdasan-buatan"),
        ("pbol", "pemrograman-berorientasi-objek-lanjut"),  # initials of a 4-word name
        ("Basis Data", "basis-data"),
    ],
)
def test_positive_set(text, slug):
    assert slug_of(text, R) == slug


@pytest.mark.parametrize(
    "text",
    [
        "pemrograman",  # shared first token alone decides nothing
        "pemrograman web",  # not enough for "Web Lanjutan" and not "Mobile"
        "data",
        "tugas minggu ini",
        "tech meeting hari ini",
        "mobile",
        "mining",
        "komputer",
        "laporan praktikum",
        "pbo",  # initials of three of the four words are not enough
        "",
    ],
)
def test_negative_set_matches_nothing(text):
    assert slug_of(text, R) is None


def test_pemrograman_mobile_is_not_confused_with_web_lanjutan_either_way():
    only_two = refs(["Pemrograman Mobile", "Pemrograman Web Lanjutan"])
    assert slug_of("pemrograman mobile", only_two) == "pemrograman-mobile"
    assert slug_of("pemrograman web lanjutan", only_two) == "pemrograman-web-lanjutan"
    assert slug_of("pemrograman mobil", only_two) in (None, "pemrograman-mobile")
    assert slug_of("pemrograman", only_two) is None
    assert slug_of("pemrograman web", only_two) is None


def test_big_data_and_data_mining_are_distinct_even_without_spaces():
    two = refs(["Big Data", "Data Mining"])
    assert slug_of("bigdata", two) == "big-data"
    assert slug_of("datamining", two) == "data-mining"
    assert slug_of("data", two) is None
    assert slug_of("tugas data kelompok 3", two) is None
    assert slug_of("big data dan data mining", two) is None  # both named: ambiguous, ask
    assert word_score("bigdata", "datamining") == 0.0
    assert course_match._compact_score(["bigdata"], {"datamining"}) < MIN_SCORE


def test_two_names_in_the_text_are_ambiguous_and_listed_as_candidates():
    two = refs(["Big Data", "Data Mining"])
    result = decide("Big Data dan Data Mining", two)
    assert result.best is None and {c.slug for c in result.ambiguous} == {"big-data", "data-mining"}


def test_longer_name_wins_over_the_shorter_name_it_contains():
    pair = refs(["Pemrograman Web", "Pemrograman Web Lanjutan"])
    assert slug_of("pemrograman web lanjutan", pair) == "pemrograman-web-lanjutan"
    assert slug_of("pemrograman web", pair) == "pemrograman-web"


def test_level_suffix_is_optional_but_a_different_level_is_rejected():
    levels = refs(["Algoritma dan Pemrograman 1", "Algoritma dan Pemrograman 2"])
    assert slug_of("algoritma pemrograman 2", levels) == "algoritma-dan-pemrograman-2"
    assert slug_of("algoritma dan pemrograman 1", levels) == "algoritma-dan-pemrograman-1"
    assert slug_of("algoritma pemrograman", levels) is None  # both plausible: ask
    only_one = refs(["Algoritma dan Pemrograman 2"])
    assert slug_of("algoritma pemrograman", only_one) == "algoritma-dan-pemrograman-2"
    assert slug_of("algoritma pemrograman 1", only_one) is None
    roman = refs(["Basis Data II"])
    assert slug_of("basis data", roman) == "basis-data-ii"
    assert slug_of("basis data i", roman) is None  # level I is not level II, not even as a typo
    assert slug_of("basisdatai", roman) is None


def test_exact_matches_are_high_and_fuzzy_ones_are_medium():
    assert match_course("Data Mining", R)[1] == "high"
    assert match_course("datamining", R)[1] == "high"
    assert match_course("entreprenour", R)[1] == "medium"
    assert match_course("entre", R)[1] == "medium"
    assert match_course("pbol", R)[1] == "medium"


def test_initials_must_be_unique():
    twin = refs(["Pemrograman Berorientasi Objek", "Pengolahan Basis Objek"])
    assert slug_of("pbo", twin) is None
    assert {c.slug for c in decide("pbo", twin).ambiguous} == {"pemrograman-berorientasi-objek", "pengolahan-basis-objek"}


def test_same_course_in_two_classes_is_not_ambiguous():
    both = refs_for_courses([
        Course(1, "A", "Data Mining PAGI1 (2026 Ganjil)"),
        Course(2, "B", "Data Mining SORE1 (2026 Ganjil)"),
    ])
    assert len(both) == 2 and slug_of("tugas data mining", both) == "data-mining"


def test_course_code_matches_exactly():
    coded = refs_for_courses([
        Course(1, "CS23A0101", "CS23A0101 - Entrepreneur PAGI1 (2026 Ganjil)"),
        Course(2, "CS23A0200", "CS23A0200 - Data Mining (2026 Ganjil)"),
    ])
    assert slug_of("kode CS23A0101 kelas A", coded) == "entrepreneur"
    assert slug_of("kode CS23A0999", coded) is None


def test_thresholds_are_documented_constants():
    assert 0.5 < MIN_SCORE < 1 and 0 < MARGIN < 0.2
    assert course_match.WORD_RATIO >= MIN_SCORE and course_match.COMPACT_RATIO > course_match.WORD_RATIO


def test_word_score_negative_pairs():
    for word, target in [("mobile", "lanjutan"), ("data", "date"), ("dasar", "datar"), ("web", "wet"), ("mining", "mapping")]:
        assert word_score(word, target) == 0.0, (word, target)
    assert word_score("entreprenour", "entrepreneur") >= MIN_SCORE
    assert word_score("2", "3") == 0.0


# ---------------------------------------------------------------- routing
def pick(content=(), topic=(), name=(), explicit=""):
    return route(explicit=explicit, content_texts=list(content), topic_texts=list(topic),
                 name_texts=list(name), courses=R)


def test_route_evidence_order_is_unchanged():
    assert pick(content=["Entrepreneur"], topic=["Big Data"], name=["datamining.pdf"]).choice.source == "content"
    assert pick(content=["x"], topic=["bahas big data"], name=["datamining.pdf"]).choice.source == "topic"
    assert pick(content=["x"], topic=["y"], name=["datamining.pdf"]).choice.source == "name"
    assert pick(content=["Entrepreneur"], explicit="dokumen/a").choice.folder == "dokumen/a"


def test_route_returns_semester_folder_and_never_a_legacy_name():
    choice = pick(content=["Pemrograman Mobile"]).choice
    assert choice.folder == "courses/2026-ganjil/pemrograman-mobile"


def test_route_asks_when_content_is_ambiguous_even_if_the_file_name_is_clear():
    r = pick(content=["Big Data dan Data Mining"], name=["tugas-entrepreneur.pdf"])
    assert r.choice is None and {c.slug for c in r.candidates} == {"big-data", "data-mining"}


def test_route_lets_a_weaker_tier_resolve_an_ambiguous_one_only_inside_the_candidates():
    r = pick(content=["Big Data dan Data Mining"], topic=["lagi bahas data mining"])
    assert r.choice.course == "data mining" and r.choice.source == "topic"
    # topic names another course than the two candidates: contradiction, so ask
    r = pick(content=["Big Data dan Data Mining"], topic=["lagi bahas entrepreneur"])
    assert r.choice is None and len(r.candidates) == 2


def test_no_evidence_gives_no_choice_and_no_candidates():
    r = pick(content=["scan 0042"], topic=["halo"], name=["scan-0042.pdf"])
    assert r.choice is None and r.candidates == ()
