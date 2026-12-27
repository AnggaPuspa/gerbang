"""Pure fuzzy matching of a spoken task reference to LMS assignments.

"uas entre", "uas entrepr" and "uas entreprenour" all point at "UAS Entrepreneur".
Every query word must match a word of the assignment name or course name (exact,
prefix, abbreviation or small typo). The best candidates are returned; more than one
is returned only when they score about the same, so the caller asks only then.
No I/O, no logging.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Sequence

from app.lms.course_names import clean_course_name
from app.lms.parse import normalize

_SPLIT = re.compile(r"[^a-z0-9]+")
_STOP = frozenset(
    {"ke", "tugas", "yang", "ini", "itu", "dan", "untuk", "kumpulkan", "kumpul", "submit", "dong", "ya"}
)
MAX_QUERY_WORDS = 8
MIN_WORD_SCORE = 0.8
TIE_MARGIN = 0.06


def _words(text: str) -> list[str]:
    return [w for w in _SPLIT.split(normalize(text)) if w]


def _subsequence(word: str, target: str) -> bool:
    it = iter(target)
    return all(ch in it for ch in word)


def _word_score(word: str, targets: list[str], joined: str) -> float:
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
    words = [w for w in _words(query) if w not in _STOP][:MAX_QUERY_WORDS]
    if not words:
        words = _words(query)[:MAX_QUERY_WORDS]
    if not words:
        return list(items)
    scored: list[tuple[float, Any]] = []
    for item in items:
        text = f"{item.name} {clean_course_name(item.course_name) or item.course_name}"
        targets = _words(text)
        joined = " ".join(targets)
        total = 0.0
        for w in words:
            s = _word_score(w, targets, joined)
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
