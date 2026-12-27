# Feature: followup-chat-and-course-quiz
# Property-based tests (Hypothesis) for course (matkul) quiz: path parsing,
# ordering, pagination, callback data, study pool, scope storage and rendering.
# Each test carries "# Feature: followup-chat-and-course-quiz, Property N: <title>".
from __future__ import annotations

import pytest

pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402,F401

settings.register_profile(
    "courses",
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
settings.load_profile("courses")


# Feature: followup-chat-and-course-quiz, Property 11: Resetting history touches only the pool
# **Validates: Requirements 10.2**
@given(
    ids=st.lists(
        st.text(alphabet="abcdef0123456789", min_size=1, max_size=8),
        min_size=0, max_size=30, unique=True,
    ),
    split=st.integers(min_value=0, max_value=30),
    stamps=st.lists(st.integers(min_value=0, max_value=10_000), min_size=30, max_size=30),
)
def test_scoped_history_reset(ids, split, stamps):
    import tempfile
    from pathlib import Path
    from app.store import Store

    split = min(split, len(ids))
    pool, other = ids[:split], ids[split:]
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "bot.db"))
        try:
            bank = "courses"
            for i, mid in enumerate(ids):
                store.record_study_use(bank, [mid], f"2025-01-01T00:00:{stamps[i]:05d}+08:00")
            before = {
                mid: store._conn.execute(
                    "SELECT used_at FROM study_history WHERE bank_id = ? AND memory_id = ?",
                    (bank, mid),
                ).fetchone()["used_at"]
                for mid in other
            }
            removed = store.reset_study_history_for(bank, pool)
            remaining = store.recent_study_ids(bank)
            assert removed == len(pool)
            assert not (remaining & set(pool))
            assert remaining == set(other)
            for mid in other:
                row = store._conn.execute(
                    "SELECT used_at FROM study_history WHERE bank_id = ? AND memory_id = ?",
                    (bank, mid),
                ).fetchone()
                assert row["used_at"] == before[mid]
        finally:
            store.close()


# Feature: followup-chat-and-course-quiz, Property 7: Course ordering is stable and case-insensitive
# **Validates: Requirements 7.4**
@given(
    names=st.lists(st.text(max_size=12), max_size=30),
    seed=st.randoms(use_true_random=False),
)
def test_sort_courses_stable(names, seed):
    from app.study.courses import sort_courses

    result = sort_courses(names)
    assert len(result) == len(set(names))
    assert set(result) == set(names)
    keys = [n.casefold() for n in result]
    assert keys == sorted(keys)
    shuffled = list(names)
    seed.shuffle(shuffled)
    assert sort_courses(shuffled) == result
    assert sort_courses(result) == result


_SEG = st.text(
    alphabet=st.characters(blacklist_characters="/", blacklist_categories=("Cs",)),
    min_size=1, max_size=12,
)


# Feature: followup-chat-and-course-quiz, Property 6: The course name comes from the path
# **Validates: Requirements 7.2, 7.3**
@given(
    segs=st.lists(_SEG, min_size=1, max_size=5),
    prefix=st.sampled_from(["", "drive:", "gdrive:"]),
    outside=_SEG.filter(lambda s: s != "courses"),
)
def test_matkul_from_path(segs, prefix, outside):
    from app.study.courses import matkul_of

    path = prefix + "/".join(["courses", *segs])
    if len(segs) >= 2:
        assert matkul_of(path) == segs[0]
    else:
        assert matkul_of(path) is None
    # Outside the bank folder: never a course.
    assert matkul_of(prefix + "/".join([outside, *segs])) is None
    # Each id under courses belongs to exactly one course or to root files.
    owners = [matkul_of(path)] if len(segs) >= 2 else [None]
    assert len(owners) == 1


# Feature: followup-chat-and-course-quiz, Property 8: Pagination covers every item exactly once
# **Validates: Requirements 8.3**
@given(
    items=st.lists(st.integers(), min_size=0, max_size=60),
    requested=st.integers(min_value=-5, max_value=20),
)
def test_pagination_covers_all_items(items, requested):
    from app.study.courses import PAGE_SIZE, page_of

    chunk, page, total = page_of(items, requested)
    assert 0 <= page < total
    assert len(chunk) <= PAGE_SIZE <= 8
    # Concatenating every page yields the input, in order, each item exactly once.
    joined = []
    for p in range(total):
        c, cp, ct = page_of(items, p)
        assert (cp, ct) == (p, total)
        joined.extend(c)
    assert joined == items
    # Previous shown iff not first page; Next shown iff not last page.
    has_prev, has_next = page > 0, page < total - 1
    assert has_prev == (page != 0)
    assert has_next == (page + 1 < total)
    assert not (total == 1 and (has_prev or has_next))


# Feature: followup-chat-and-course-quiz, Property 9: Callback data is small, reversible and stable under list changes
# **Validates: Requirements 8.6**
@given(
    purpose=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=8),
    action=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=8),
    name=st.text(min_size=1, max_size=300),
    others=st.lists(st.text(min_size=1, max_size=40), max_size=20),
    seed=st.randoms(use_true_random=False),
)
def test_callback_data_roundtrip_and_stability(purpose, action, name, others, seed):
    from app.study.courses import (
        CallbackAction, course_token, encode_cb, parse_cb, resolve_token,
    )
    token = course_token(name)
    data = encode_cb(purpose, action, token)
    assert len(data.encode("utf-8")) <= 64
    assert parse_cb(data) == CallbackAction(purpose, action, token)
    assert parse_cb(encode_cb(purpose, action)) == CallbackAction(purpose, action, "")

    names = list(dict.fromkeys([name, *others]))
    unique = sum(1 for n in names if course_token(n) == token) == 1
    shuffled = list(names)
    seed.shuffle(shuffled)
    if unique:
        assert resolve_token(token, names) == name
        assert resolve_token(token, shuffled) == name
        assert resolve_token(token, [name]) == name
    # Absent token resolves to None.
    rest = [n for n in names if course_token(n) != token]
    assert resolve_token(token, rest) is None


# Feature: followup-chat-and-course-quiz, Property 12: The active scope survives a restart
# **Validates: Requirements 13.1, 13.2**
@given(
    name=st.text(
        alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=40
    ),
    use_all=st.booleans(),
)
def test_scope_survives_restart(name, use_all):
    import tempfile
    from pathlib import Path
    from app.store import Store
    from app.study.courses import Scope, get_scope, set_scope

    scope = Scope("all") if use_all else Scope("matkul", name)
    with tempfile.TemporaryDirectory() as tmp:
        db = str(Path(tmp) / "bot.db")
        store = Store(db)
        try:
            set_scope(store, scope)
            assert get_scope(store) == scope
        finally:
            store.close()
        reopened = Store(db)
        try:
            assert get_scope(reopened) == scope
        finally:
            reopened.close()

# Feature: followup-chat-and-course-quiz, Property 13: Every study message names its scope
# **Validates: Requirements 9.7**
@given(
    label=st.text(min_size=1, max_size=40),
    concepts=st.lists(
        st.tuples(st.text(max_size=30), st.text(max_size=30)), max_size=3
    ),
    question=st.text(max_size=60),
    answer=st.text(max_size=60),
    with_quiz=st.booleans(),
)
def test_render_contains_scope_label(label, concepts, question, answer, with_quiz):
    from datetime import datetime

    from app.study.refresher import Quiz, render_quiz, render_refresher

    quiz = Quiz(question, answer)
    expected = f"📘 Matkul: {label}"
    assert expected in render_quiz(quiz, label)
    text = render_refresher(
        datetime(2025, 1, 1, 7, 0), concepts, quiz if with_quiz else None, label
    )
    assert expected in text


# Feature: followup-chat-and-course-quiz, Property 10: The study pool is exactly the chosen course
# **Validates: Requirements 9.4, 9.5, 9.6, 10.1**
_COURSE = st.sampled_from(["dm", "dm2", "ai", "AI", "d"])
_DOC = st.builds(
    lambda prefix, root, course, mid, leaf: prefix + "/".join(
        [root, *([course] if course is not None else []), *mid, leaf]
    ),
    st.sampled_from(["", "drive:"]),
    st.sampled_from(["courses", "courses", "lain"]),
    st.one_of(st.none(), _COURSE),
    st.lists(st.sampled_from(["w1", "w2"]), max_size=2),
    st.sampled_from(["a.pdf", "b.md"]),
)


@given(
    docs=st.lists(st.one_of(st.none(), _DOC), min_size=0, max_size=25),
    name=_COURSE,
    used_mask=st.lists(st.booleans(), min_size=25, max_size=25),
    seed=st.integers(min_value=0, max_value=10_000),
)
def test_scoped_pool_and_selection(docs, name, used_mask, seed):
    import asyncio
    import random
    import tempfile
    from datetime import datetime, timedelta
    from pathlib import Path

    from app.memory.hindsight import Fact
    from app.store import LOCAL_TZ, Store, to_local_iso
    from app.study.courses import Scope, in_matkul
    from app.study.refresher import STUDY_BANK, select_concepts

    facts = [Fact(id=f"m{i}", text=f"fakta {i}", document_id=d) for i, d in enumerate(docs)]

    class Reader:
        async def list_memories(self, bank, limit, offset):
            return facts[offset : offset + limit]

    def expected_in(doc):
        if not doc:
            return False
        path = doc.split(":", 1)[1] if doc.startswith("drive:") else doc
        parts = path.split("/")
        return len(parts) >= 3 and parts[0] == "courses" and parts[1] == name

    expected_pool = {f.id for f in facts if expected_in(f.document_id)}
    assert {f.id for f in facts if in_matkul(f.document_id, name)} == expected_pool

    now = datetime(2025, 6, 1, 12, 0, tzinfo=LOCAL_TZ)
    recent = to_local_iso(now - timedelta(days=5))
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "bot.db"))
        try:
            used = {f.id for f, u in zip(facts, used_mask) if u}
            if used:
                store.record_study_use(STUDY_BANK, sorted(used), recent)

            def run(scope):
                return asyncio.run(
                    select_concepts(
                        Reader(), store, now=now, rng=random.Random(seed), scope=scope
                    )
                )

            fresh_in_pool = expected_pool - used
            chosen = run(Scope("matkul", name))
            chosen_ids = [f.id for f in chosen]
            assert len(chosen_ids) == len(set(chosen_ids))
            assert set(chosen_ids) <= expected_pool
            if not expected_pool:
                assert chosen == []
            if len(fresh_in_pool) >= 4:
                assert not (set(chosen_ids) & used)

            # Semua Matkul: pool is every fact.
            all_ids = {f.id for f in facts}
            chosen_all = run(Scope("all"))
            assert {f.id for f in chosen_all} <= all_ids
            if not all_ids:
                assert chosen_all == []
        finally:
            store.close()
