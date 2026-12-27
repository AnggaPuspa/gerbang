"""Adapted from gerbang-bot app/uploads/course_match.py and app/lms/task_match.py.

Match free text (cover, caption, chat topic, file name) to active courses. Pure, no I/O.

A course matches only when EVERY content word of its clean name is found in the text, so a
shared first word never decides ("Pemrograman Mobile" vs "Pemrograman Web Lanjutan",
"Big Data" vs "Data Mining"). A word is found by, strongest first: exact word, prefix or
abbreviation ("entre"), small typo, or the whole name written as one word ("datamining",
"entreprenour"). A trailing number or roman numeral ("2", "II") may be missing from the
text at a small penalty. Initials ("pbo") match only for names of 3+ words.

Decision: the best course must score >= MIN_SCORE; when a second course is within MARGIN
(and is not simply a shorter name contained in the best one) the result is ambiguous and
the caller asks the user. No logging of text or names.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Sequence

from app.lms_live.course_names import clean_course_name

MAX_COURSES = 50
MAX_TEXT = 4000
MAX_WINDOW = 4
MAX_TARGETS = 6
MIN_SCORE = 0.80  # lowest score that counts as a match
MARGIN = 0.08  # a runner-up closer than this makes the result ambiguous
WORD_RATIO = 0.84  # SequenceMatcher ratio for a typo inside one word
COMPACT_RATIO = 0.88  # same, for the whole name written without spaces
PREFIX_MIN = 5
SOFT_PENALTY = 0.10
INITIALS_SCORE = 0.82
MAX_CANDIDATES = 4

def normalize(text: str) -> str:
    """Lowercase, accent-free, single-spaced text for matching."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(plain.lower().split())


_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_GENERIC = frozenset({"dan", "of", "the", "ke", "dari", "untuk", "pada", "dengan", "in", "and"})
_TAIL = re.compile(r"(\d+|[ivx]{1,4})$")
_LEVEL = re.compile(r"^(?:\d{1,2}|i{1,3}|iv|v|vi{1,3}|ix|x)$")


@dataclass(frozen=True)
class Match:
    course: Any
    score: float
    exact: bool
    weight: int  # total length of the name words, to prefer the longer name


@dataclass(frozen=True)
class MatchResult:
    best: Match | None
    ambiguous: tuple[Any, ...] = ()  # courses to ask about when best is None


def words_of(text: str) -> list[str]:
    return [w for w in _NON_ALNUM.split(normalize(text)[:MAX_TEXT]) if w]


def _subsequence(word: str, target: str) -> bool:
    it = iter(target)
    return all(ch in it for ch in word)


def word_score(word: str, target: str) -> float:
    """0 when the word does not stand for the target, else a score in [MIN_SCORE, 1]."""
    if word == target:
        return 1.0
    if any(ch.isdigit() for ch in word + target):
        return 0.0  # numbers and codes must be exact
    if len(word) >= PREFIX_MIN and target.startswith(word):
        return 0.92
    if len(word) >= 5 and len(target) >= 8 and word[:3] == target[:3] and _subsequence(word, target):
        return 0.88
    if (
        len(word) >= 5 and len(target) >= 5 and word[0] == target[0]
        and abs(len(word) - len(target)) <= 3
    ):
        ratio = SequenceMatcher(None, word, target).ratio()
        if ratio >= WORD_RATIO:
            return min(ratio, 0.95)
    return 0.0


def _targets(name: str) -> list[str]:
    return [w for w in words_of(name) if w not in _GENERIC]


def _same_level(a: str, b: str) -> bool:
    """A typo may not turn "...1" into "...2" or "...ii" into "...i"."""
    ma, mb = _TAIL.search(a), _TAIL.search(b)
    return (ma.group(1) if ma else "") == (mb.group(1) if mb else "")


def _compact_score(words: list[str], compacts: set[str]) -> float:
    best = 0.0
    for size in range(1, MAX_WINDOW + 1):
        for i in range(len(words) - size + 1):
            win = "".join(words[i : i + size])
            for comp in compacts:
                if win == comp:
                    return 1.0
                if (
                    len(comp) >= 8 and len(win) >= 7 and win[0] == comp[0]
                    and abs(len(win) - len(comp)) <= 3 and _same_level(win, comp)
                ):
                    ratio = SequenceMatcher(None, win, comp).ratio()
                    if ratio >= COMPACT_RATIO:
                        best = max(best, min(ratio, 0.95))
    return best


def _token_score(targets: list[str], vocab: set[str], words: list[str]) -> tuple[float, bool]:
    """(score, exact) when every content word is found; (0, False) otherwise."""
    soft = targets[-1] if len(targets) > 1 and _LEVEL.match(targets[-1]) else ""
    scores: list[float] = []
    for target in targets:
        best = max((word_score(w, target) for w in vocab), default=0.0)
        if best >= MIN_SCORE:
            scores.append(best)
        elif target == soft and not any(_LEVEL.match(w) for w in vocab):
            scores.append(1.0 - SOFT_PENALTY)  # "Basis Data" for "Basis Data II"
        else:
            return 0.0, False
    score = sum(scores) / len(scores)
    return score, all(s == 1.0 for s in scores)


def _score_course(course: Any, words: list[str], vocab: set[str], squashed: str) -> Match | None:
    name_words = words_of(course.name)
    targets = [w for w in name_words if w not in _GENERIC]
    if not targets or len(targets) > MAX_TARGETS:
        return None
    weight = sum(len(t) for t in targets)
    code = getattr(course, "code", "")
    if code and code in squashed:
        return Match(course, 1.0, True, weight)
    score, exact = _token_score(targets, vocab, words)
    compact = _compact_score(words, {"".join(targets), "".join(name_words)})
    if compact > score:
        score, exact = compact, compact == 1.0
    if score < MIN_SCORE and len(targets) >= 3 and "".join(t[0] for t in targets) in vocab:
        score, exact = INITIALS_SCORE, False
    return Match(course, score, exact, weight) if score >= MIN_SCORE else None


def _collapse(matches: list[Match]) -> list[Match]:
    """One match per folder: the same course enrolled in two classes is not ambiguous."""
    seen: set[tuple[str, str]] = set()
    out: list[Match] = []
    for m in matches:
        key = (getattr(m.course, "semester", ""), getattr(m.course, "slug", m.course.name))
        if key not in seen:
            seen.add(key)
            out.append(m)
    return out


def _contains(big: Any, small: Any) -> bool:
    a, b = set(_targets(big.name)), set(_targets(small.name))
    return b < a


def decide(text: str, courses: Sequence[Any]) -> MatchResult:
    """Best course, or the ambiguous candidates when two are about equally plausible."""
    words = words_of(text)
    if not words:
        return MatchResult(None)
    vocab = set(words)
    squashed = "".join(words)
    found = [m for c in courses[:MAX_COURSES] if (m := _score_course(c, words, vocab, squashed))]
    if not found:
        return MatchResult(None)
    found = _collapse(sorted(found, key=lambda m: (m.score, m.weight), reverse=True))
    best = found[0]
    rivals = [
        m for m in found[1:]
        if best.score - m.score < MARGIN and not _contains(best.course, m.course)
    ]
    if rivals:
        return MatchResult(None, tuple(m.course for m in [best, *rivals][:MAX_CANDIDATES]))
    return MatchResult(best)


def match_course(text: str, courses: Sequence[Any]) -> tuple[Any, str] | None:
    """(course, "high"|"medium") when exactly one best course is named in text."""
    best = decide(text, courses).best
    if best is None:
        return None
    return best.course, "high" if best.exact else "medium"


_SPLIT = re.compile(r"[^a-z0-9]+")
_STOP = frozenset(
    {"ke", "tugas", "yang", "ini", "itu", "dan", "untuk", "kumpulkan", "kumpul", "submit", "dong", "ya"}
)
MAX_QUERY_WORDS = 8
MIN_WORD_SCORE = 0.8
TIE_MARGIN = 0.06


def _task_words(text: str) -> list[str]:
    return [w for w in _SPLIT.split(normalize(text)) if w]


def _task_word_score(word: str, targets: list[str], joined: str) -> float:
    if word in targets:
        return 1.0
    if len(word) >= 3 and word in joined:
        return 1.0  # substring, as the older all-words match did
    best = 0.0
    for t in targets:
        if len(word) >= 4 and t.startswith(word):
            best = max(best, 0.95)
        elif len(word) >= 4 and len(t) >= 7 and word[:3] == t[:3] and _subsequence(word, t):
            best = max(best, 0.9)  # abbreviation such as "entre"
        elif len(word) >= 5 and len(t) >= 5:
            ratio = SequenceMatcher(None, word, t).ratio()
            if ratio >= MIN_WORD_SCORE:
                best = max(best, ratio)
    return best


def match_assignments(query: str, items: Sequence[Any]) -> list[Any]:
    """Items (objects with ``name`` and ``course_name``) that match the query.

    Empty query returns every item. An empty result means no match; a result with
    several items means the match is ambiguous.
    """
    words = [w for w in _task_words(query) if w not in _STOP][:MAX_QUERY_WORDS]
    if not words:
        words = _task_words(query)[:MAX_QUERY_WORDS]
    if not words:
        return list(items)
    scored: list[tuple[float, Any]] = []
    for item in items:
        text = f"{item.name} {clean_course_name(item.course_name) or item.course_name}"
        targets = _task_words(text)
        joined = " ".join(targets)
        total = 0.0
        for w in words:
            s = _task_word_score(w, targets, joined)
            if s < MIN_WORD_SCORE:
                total = -1.0
                break
            total += s
        if total >= 0:
            scored.append((total / len(words), item))
    if not scored:
        return []
    top = max(s for s, _ in scored)
    return [item for s, item in scored if s >= top - TIE_MARGIN]


def numbered_choices(names: Sequence[str], limit: int = MAX_CANDIDATES) -> str:
    """Numbered list ("1. Name") the caller shows when a match is ambiguous."""
    return "\n".join(f"{i}. {name}" for i, name in enumerate(names[:limit], 1))


def pick_choice(answer: str, count: int) -> int | None:
    """0-based index for an answer such as "2", or None when it is not a valid choice."""
    text = (answer or "").strip().rstrip(".")
    if text.isdigit() and 1 <= int(text) <= count:
        return int(text) - 1
    return None
