"""Unit tests for the Matkul picker in app/study/courses.py.

Validates: Requirements 8.1-8.7, 9.3
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from telegram.error import BadRequest

from app import texts
from app.memory.hindsight import Fact
from app.store import Store
from app.study import courses
from app.study.courses import ALL_SCOPE, CourseFolder, CourseList, Scope

GOOD = json.dumps(
    {
        "concepts": [{"title": f"K{i}", "summary": f"S{i}"} for i in range(3)],
        "quiz": {"question": "Apa itu ERD?", "expected_answer": "Diagram entitas"},
    }
)


def make_list(n: int, **kw) -> CourseList:
    return CourseList(tuple(CourseFolder(f"MK{i:02d}", 1, 1) for i in range(n)), **kw)


def labels(markup) -> list[list[str]]:
    return [[b.text for b in row] for row in markup.inline_keyboard]


def all_buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def nav_labels(markup) -> list[str]:
    return [t for t in labels(markup)[-1] if "Sebelumnya" in t or "Berikutnya" in t]


# ---- keyboards ---------------------------------------------------------------


def test_keyboard_zero_courses_only_all_button():
    text, markup = courses.build_picker(make_list(0), 0, None, "s")
    assert labels(markup) == [[texts.SCOPE_ALL_LABEL]]
    assert "1/1" in text


def test_keyboard_one_course_no_nav():
    _, markup = courses.build_picker(make_list(1), 0, None, "s")
    assert labels(markup) == [[texts.SCOPE_ALL_LABEL], ["MK00"]]


def test_keyboard_eight_courses_single_page_two_per_row():
    _, markup = courses.build_picker(make_list(8), 0, None, "s")
    rows = labels(markup)
    assert len(rows) == 1 + 4
    assert all(len(r) == 2 for r in rows[1:])
    assert nav_labels(markup) == []


def test_keyboard_nine_courses_next_only_then_previous_only():
    text, markup = courses.build_picker(make_list(9), 0, None, "s")
    assert "1/2" in text
    assert len(all_buttons(markup)) == 1 + 8 + 1
    assert nav_labels(markup) == ["Berikutnya ➡"]
    text2, markup2 = courses.build_picker(make_list(9), 1, None, "s")
    assert "2/2" in text2
    assert labels(markup2)[1:-1] == [["MK08"]]
    assert nav_labels(markup2) == ["⬅ Sebelumnya"]


def test_keyboard_seventeen_courses_middle_page_has_both():
    cl = make_list(17)
    _, first = courses.build_picker(cl, 0, None, "s")
    _, mid = courses.build_picker(cl, 1, None, "s")
    _, last = courses.build_picker(cl, 2, None, "s")
    assert nav_labels(first) == ["Berikutnya ➡"]
    assert nav_labels(mid) == ["⬅ Sebelumnya", "Berikutnya ➡"]
    assert nav_labels(last) == ["⬅ Sebelumnya"]
    assert labels(last)[1:-1] == [["MK16"]]


def test_notes_for_incomplete_and_unreadable_lists():
    text, _ = courses.build_picker(make_list(1, complete=False), 0, None, "s")
    assert texts.MATKUL_LIST_INCOMPLETE in text
    text, _ = courses.build_picker(CourseList((), complete=False, failed=True), 0, None, "s")
    assert texts.MATKUL_LIST_UNREADABLE in text


# ---- check mark --------------------------------------------------------------


def test_check_mark_on_active_course_only():
    _, markup = courses.build_picker(make_list(3), 0, Scope("matkul", "MK01"), "s")
    marked = [b.text for b in all_buttons(markup) if b.text.startswith(courses.CHECK)]
    assert marked == [courses.CHECK + "MK01"]


def test_check_mark_on_all_scope():
    _, markup = courses.build_picker(make_list(2), 0, ALL_SCOPE, "s")
    marked = [b.text for b in all_buttons(markup) if b.text.startswith(courses.CHECK)]
    assert marked == [courses.CHECK + texts.SCOPE_ALL_LABEL]


def test_no_check_mark_without_scope():
    _, markup = courses.build_picker(make_list(2), 0, None, "s")
    assert not any(courses.CHECK in b.text for b in all_buttons(markup))


# ---- callback data size ------------------------------------------------------


@pytest.mark.parametrize("purpose", ["s", "q", "r"])
def test_callback_data_within_64_bytes(purpose):
    long_names = ("Ünïcode Matkul Panjang " * 10 + "😀").strip()
    cl = CourseList(tuple(CourseFolder(f"{long_names}{i}", 1, 1) for i in range(20)))
    for page in range(3):
        _, markup = courses.build_picker(cl, page, None, purpose)
        for b in all_buttons(markup):
            assert len(b.callback_data.encode("utf-8")) <= 64
            assert courses.parse_cb(b.callback_data) is not None


# ---- callback handling ---------------------------------------------------------


class FakeQuery:
    def __init__(self, data, chat_id=7, edit_error=None):
        self.data = data
        self.message = SimpleNamespace(chat_id=chat_id)
        self.answers = 0
        self.edits: list[tuple[str, object]] = []
        self.edit_error = edit_error

    async def answer(self, *a, **k):
        self.answers += 1

    async def edit_message_text(self, text, reply_markup=None):
        self.edits.append((text, reply_markup))
        if self.edit_error:
            raise self.edit_error


class FakeBot:
    def __init__(self):
        self.sent: list[str] = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)
        return SimpleNamespace(message_id=100 + len(self.sent))


class FakeReader:
    def __init__(self, facts):
        self.facts = facts

    async def list_memories(self, bank, limit, offset):
        return self.facts[offset : offset + limit]


class FakeRouter:
    def __init__(self):
        self.calls = 0

    async def chat(self, messages, **kw):
        self.calls += 1
        return SimpleNamespace(text=GOOD, model="m")


class Env:
    def __init__(self, store, course_list, facts):
        self.store = store
        self.bot = FakeBot()
        self.router = FakeRouter()
        self.course_list = course_list
        data = {
            "settings": SimpleNamespace(bridge_db_path="unused"),
            "hindsight": FakeReader(facts),
            "store": store,
            "router": self.router,
            "allowed_user_id": 7,
        }
        self.context = SimpleNamespace(
            application=SimpleNamespace(bot_data=data), bot=self.bot
        )

    def tap(self, data, **kw) -> FakeQuery:
        query = FakeQuery(data, **kw)
        update = SimpleNamespace(callback_query=query)
        asyncio.run(courses.matkul_callback(update, self.context))
        return query


def tok(name: str) -> str:
    return courses.course_token(name)


def fact(i: int, course: str) -> Fact:
    return Fact(id=f"m{course}{i}", text=f"fakta {course} {i}", document_id=f"courses/{course}/f{i}.md")


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def env(store, monkeypatch):
    cl = CourseList(
        (CourseFolder("DM", 2, 2), CourseFolder("EMPTY", 1, 0), CourseFolder("PBO", 2, 2))
    )
    e = Env(store, cl, [fact(0, "DM"), fact(1, "DM"), fact(0, "PBO"), fact(1, "PBO")])

    async def fake_load(settings, reader):
        return e.course_list

    monkeypatch.setattr(courses, "load_course_list", fake_load)
    return e


def test_paging_edits_same_message_with_new_page(store, monkeypatch):
    cl = make_list(17)

    async def fake_load(settings, reader):
        return cl

    monkeypatch.setattr(courses, "load_course_list", fake_load)
    e = Env(store, cl, [])
    q = e.tap(courses.encode_cb("s", "p", "1"))
    assert q.answers == 1
    assert len(q.edits) == 1
    text, markup = q.edits[0]
    assert "2/3" in text
    assert nav_labels(markup) == ["⬅ Sebelumnya", "Berikutnya ➡"]
    assert e.bot.sent == []


def test_stale_token_rebuilds_picker_with_note(env):
    q = env.tap(courses.encode_cb("s", "c", "deadbeef"))
    assert q.answers == 1
    text, markup = q.edits[0]
    assert text.startswith(texts.MATKUL_STALE)
    assert markup is not None
    assert courses.get_scope(env.store) is None


def test_ambiguous_token_is_treated_as_stale(env, monkeypatch):
    monkeypatch.setattr(courses, "course_token", lambda n: "same")
    q = env.tap(courses.encode_cb("s", "c", "same"))
    assert q.edits[0][0].startswith(texts.MATKUL_STALE)
    assert courses.get_scope(env.store) is None


def test_message_not_modified_is_ignored(env):
    q = env.tap(courses.encode_cb("s", "p", "0"), edit_error=BadRequest("Message is not modified"))
    assert q.answers == 1
    assert len(q.edits) == 1


def test_other_bad_request_propagates(env):
    with pytest.raises(BadRequest):
        env.tap(courses.encode_cb("s", "p", "0"), edit_error=BadRequest("chat not found"))


@pytest.mark.parametrize("data", ["", "garbage", "mk:x:a", "mk:s", "other:s:a", "mk:s:zzz"])
def test_ignored_taps_still_answer(env, data):
    q = env.tap(data)
    assert q.answers == 1
    assert env.bot.sent == []
    assert courses.get_scope(env.store) is None


def test_every_handled_tap_answers_once(env):
    for data in (
        courses.encode_cb("s", "a"),
        courses.encode_cb("s", "c", tok("DM")),
        courses.encode_cb("s", "p", "x"),
        courses.encode_cb("s", "c", "nope"),
    ):
        assert env.tap(data).answers == 1


# ---- purpose s -----------------------------------------------------------------


def test_purpose_s_sets_matkul_scope_without_quiz(env):
    q = env.tap(courses.encode_cb("s", "c", tok("DM")))
    assert courses.get_scope(env.store) == Scope("matkul", "DM")
    assert q.edits == [(texts.MATKUL_ACTIVE_SET.format(label="DM"), None)]
    assert env.bot.sent == []
    assert env.router.calls == 0
    assert env.store.get_active_quiz() is None


def test_purpose_s_all_sets_all_scope(env):
    q = env.tap(courses.encode_cb("s", "a"))
    assert courses.get_scope(env.store) == ALL_SCOPE
    assert q.edits[0][0] == texts.MATKUL_ACTIVE_SET.format(label=texts.SCOPE_ALL_LABEL)
    assert env.bot.sent == []


# ---- purposes q and r ------------------------------------------------------------


def test_purpose_q_sends_quiz_and_sets_scope(env):
    q = env.tap(courses.encode_cb("q", "c", tok("DM")))
    assert [e[0] for e in q.edits][0] == texts.MATKUL_WORKING.format(label="DM")
    assert q.edits[0][1] is None  # keyboard removed
    assert len(env.bot.sent) == 1
    sent = env.bot.sent[0]
    assert "Apa itu ERD?" in sent
    assert texts.STUDY_SCOPE_LINE.format(label="DM") in sent
    assert "K0" not in sent  # quiz only, no concepts
    assert courses.get_scope(env.store) == Scope("matkul", "DM")
    assert q.edits[-1][0] == texts.MATKUL_ACTIVE_SET.format(label="DM")


def test_purpose_r_sends_refresher_with_concepts_and_sets_scope(env):
    env.tap(courses.encode_cb("r", "c", tok("PBO")))
    assert len(env.bot.sent) == 1
    sent = env.bot.sent[0]
    assert "K0" in sent and "Apa itu ERD?" in sent
    assert texts.STUDY_SCOPE_LINE.format(label="PBO") in sent
    assert courses.get_scope(env.store) == Scope("matkul", "PBO")


def test_purpose_q_all_scope_labelled_semua(env):
    env.tap(courses.encode_cb("q", "a"))
    assert texts.STUDY_SCOPE_LINE.format(label=texts.SCOPE_ALL_LABEL) in env.bot.sent[0]
    assert courses.get_scope(env.store) == ALL_SCOPE


@pytest.mark.parametrize("purpose", ["q", "r"])
def test_no_material_leaves_scope_unchanged_and_shows_picker(env, purpose):
    courses.set_scope(env.store, Scope("matkul", "PBO"))
    q = env.tap(courses.encode_cb(purpose, "c", tok("EMPTY")))
    assert env.bot.sent == []
    assert courses.get_scope(env.store) == Scope("matkul", "PBO")
    text, markup = q.edits[-1]
    assert texts.STUDY_MATKUL_EMPTY.format(label="EMPTY") in text
    assert texts.STUDY_MATKUL_PENDING.format(label="EMPTY") in text  # files > 0
    assert markup is not None
    assert any(b.text == courses.CHECK + "PBO" for b in all_buttons(markup))


def test_no_material_without_pending_files_omits_pending_note(env):
    env.course_list = CourseList((CourseFolder("EMPTY", 0, 0),))
    q = env.tap(courses.encode_cb("q", "c", tok("EMPTY")))
    text, _ = q.edits[-1]
    assert texts.STUDY_MATKUL_EMPTY.format(label="EMPTY") in text
    assert texts.STUDY_MATKUL_PENDING.format(label="EMPTY") not in text
    assert courses.get_scope(env.store) is None


def test_hindsight_error_shows_notice_without_picker(env):
    from app.memory.hindsight import HindsightError

    async def boom(bank, limit, offset):
        raise HindsightError("down")

    env.context.application.bot_data["hindsight"].list_memories = boom
    q = env.tap(courses.encode_cb("q", "c", tok("DM")))
    assert q.edits[-1] == (texts.STUDY_HINDSIGHT_DOWN, None)
    assert courses.get_scope(env.store) is None
    assert env.bot.sent == []
