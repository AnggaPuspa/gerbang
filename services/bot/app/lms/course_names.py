"""Clean LMS course names: strip class labels, codes and semester text. Pure, never raises.

"CS23A0101 - Intro to Programming PAGI1 (2026 Ganjil)" becomes "Intro to Programming" with
code "cs23a0101" and semester 2026-ganjil (PAGI1 only with GERBANG_COURSE_LABEL_PRESET=id).
Rules are generic regex families, no course names:

* semester text: "(2026 Ganjil)", "2026/2027 Genap", "Ganjil 2026", "Fall 2026", "semester 5",
  period code 20261
* class labels: "Class <x>", "Section <x>", a trailing class code such as "A1" or "B2";
  preset id adds "Kelas <x>" and shift words with an optional number (pagi, siang, sore,
  malam, reguler, karyawan, eksekutif)
* leading course code with a separator ("CS23A0101 - ") and any code like CS23A0101
* kept on purpose: numbers and roman numerals that belong to the name ("Algoritma 2",
  "Basis Data II", "Pemrograman Web Lanjut"), lone trailing letters without a digit.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from app.lms.semester import Semester, detect_semester
from app.naming import slugify

SLUG_WORDS = 5
MAX_RAW = 300

_SEM_WORDS = r"(?:ganjil|genap|gasal|fall|spring|autumn|summer|winter|odd|even)"
_BRACKET_SEMESTER = re.compile(
    rf"[\(\[][^\)\]]*(?:(?:19|20)\d{{2}}|{_SEM_WORDS})[^\)\]]*[\)\]]", re.I
)
_YEAR_TERM = re.compile(
    r"\b(?:ta\.?\s*)?(?:19|20)\d{2}\s*[/\-]\s*(?:(?:19|20)\d{2}|\d{2})\b"
    r"|\b(?:19|20)\d{2}\s*(?:semester\s+)?(?:ganjil|genap|gasal|fall|spring|autumn|odd|even)\b"
    r"|\b(?:fall|spring|autumn|odd|even)\s+(?:term\s+)?(?:19|20)\d{2}(?:\s*[/\-]\s*(?:19|20)?\d{2})?\b"
    r"|\b(?:ganjil|genap|gasal)\s*(?:ta\.?\s*)?(?:(?:19|20)\d{2}(?:\s*[/\-]\s*(?:19|20)?\d{2})?)?\b"
    r"|\b(?:semester|smt)\s*(?:\d+|ganjil|genap|gasal)\b"
    r"|(?<![0-9])(?:19|20)\d{2}[12](?![0-9])",
    re.I,
)
_CODE = re.compile(r"\b[a-z]{2,4}\d{2,3}[a-z]{0,2}\d{3,4}\b", re.I)
_LEADING_CODE = re.compile(r"^\s*[A-Za-z]{2,4}[ -]?\d{3,4}\s*[-:|/\u2013\u2014]\s*")
_TRAILING_CLASS = re.compile(r"(?:^|\s)(?:[A-Z]{1,2}\d)\s*$")
_TRAILING_DASH_LETTER = re.compile(r"\s[-\u2013\u2014]\s*[A-Z]\d?\s*$")
_PAREN_LETTER = re.compile(r"\(\s*[A-Za-z]\d?\s*\)\s*$")
_EMPTY_BRACKETS = re.compile(r"[\(\[]\s*[\)\]]")
# Indonesian campus label words, only used by the "id" preset.
_ID_SHIFT = r"(?:pagi|siang|sore|malam|reguler|karyawan|eksekutif|non[ -]?reguler)"
PRESETS = ("", "id")


def resolve_preset(raw: str | None) -> str:
    """Normalize GERBANG_COURSE_LABEL_PRESET. Unknown values raise ValueError."""
    value = (raw or "").strip().lower()
    if value in ("", "none", "generic"):
        return ""
    if value in PRESETS:
        return value
    raise ValueError("GERBANG_COURSE_LABEL_PRESET: unknown preset (use 'id' or leave empty)")


@dataclass(frozen=True)
class _ClassRules:
    label: re.Pattern[str]  # "Class B" / "Kelas Pagi 1" anywhere
    label_end: re.Pattern[str]  # "Class B" at the end
    shift: re.Pattern[str] | None  # bare shift words, id preset only


@lru_cache(maxsize=4)
def _class_rules(preset: str) -> _ClassRules:
    if preset == "id":
        word = r"(?:class|section|group|kelas)"
        inner = rf"(?:{_ID_SHIFT}\s*\d*|[a-z]\d?|\d{{1,2}}|[a-z]{{2}}\d)"
        shift = re.compile(rf"\b{_ID_SHIFT}\s*\d*\b", re.I)
    else:
        word = r"(?:class|section|group)"
        inner = r"(?:[a-z]\d?|\d{1,2}|[a-z]{2}\d)"
        shift = None
    return _ClassRules(
        label=re.compile(rf"\b{word}\s+{inner}(?![a-z0-9])", re.I),
        label_end=re.compile(rf"\b{word}\s+\S+\s*$", re.I),
        shift=shift,
    )


DEFAULT_PRESET = resolve_preset(os.environ.get("GERBANG_COURSE_LABEL_PRESET"))
_EDGE = " -\u2013\u2014:|/,.;_()[]"


@dataclass(frozen=True)
class CourseInfo:
    clean_name: str  # display name, "" when nothing usable is left
    slug: str  # kebab-case ASCII, "" when clean_name is empty
    code: str = ""  # lowercase course code such as "cs23a0101"
    semester: Semester | None = None


def _prep(text: object) -> str:
    raw = unicodedata.normalize("NFKC", str(text or ""))[:MAX_RAW]
    raw = "".join(ch if ch.isprintable() else " " for ch in raw)
    return re.sub(r"\s+", " ", raw.replace("_", " ")).strip()


def find_code(*texts: object) -> str:
    """First course code such as CS23A0101 (lowercase), or ''."""
    for text in texts:
        m = _CODE.search(_prep(text))
        if m:
            return m.group(0).lower()
    return ""


def _tidy(text: str) -> str:
    text = _EMPTY_BRACKETS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(_EDGE + " ")
    return re.sub(r"\s*[-\u2013\u2014]\s*[-\u2013\u2014]\s*", " - ", text).strip(_EDGE + " ")


def _retitle(name: str) -> str:
    letters = [c for c in name if c.isalpha()]
    if len(letters) > 4 and all(c.isupper() for c in letters):
        return name.title()
    return name


def clean_course_name(raw: object, preset: str | None = None) -> str:
    """Display name without code, semester text or class label ('' when nothing is left).

    ``preset`` defaults to GERBANG_COURSE_LABEL_PRESET: ``id`` also strips Indonesian
    class labels ("Kelas A", shift words such as PAGI or SORE).
    """
    rules = _class_rules(DEFAULT_PRESET if preset is None else preset)
    text = _prep(raw)
    if not text:
        return ""
    text = _LEADING_CODE.sub("", text)
    text = _BRACKET_SEMESTER.sub(" ", text)
    text = _YEAR_TERM.sub(" ", text)
    text = _CODE.sub(" ", text)
    text = rules.label.sub(" ", text)
    text = _PAREN_LETTER.sub("", text.rstrip())
    text = _tidy(text)
    text = rules.label_end.sub("", text)
    if rules.shift is not None:
        text = rules.shift.sub(" ", text)
    text = _tidy(text)
    text = _TRAILING_DASH_LETTER.sub("", text)
    text = _tidy(text)
    if " " in text:
        text = _TRAILING_CLASS.sub("", text)
    text = _tidy(text)
    if len(text) < 3 or not any(c.isalpha() for c in text):
        return ""
    return _retitle(text)


def course_slug(clean_name: str) -> str:
    return slugify(clean_name, max_words=SLUG_WORDS, drop_stopwords=False)


def normalize_course(
    raw_fullname: object,
    shortname: object = "",
    idnumber: object = "",
    category: object = "",
    startdate: int | float | None = 0,
) -> CourseInfo:
    """Clean name, slug, code and semester of one LMS course. Unknown shapes give empty fields."""
    try:
        name = clean_course_name(raw_fullname) or clean_course_name(shortname)
        slug = course_slug(name) if name else ""
        if not slug:
            name = ""
        texts = [str(raw_fullname or ""), str(shortname or ""), str(idnumber or ""), str(category or "")]
        return CourseInfo(
            clean_name=name,
            slug=slug,
            code=find_code(idnumber, shortname, raw_fullname),
            semester=detect_semester(texts, startdate),
        )
    except Exception:  # noqa: BLE001 - odd payloads must never break a sync
        return CourseInfo("", "")
