"""Button style audit (task 9.5; Requirements 11.1, 11.2, 11.3).

1. Only ``app/ui/kit.py`` may set ``InlineKeyboardButton(style=...)``.
2. Property 2 (layout rules) holds for a keyboard from every builder.
3. The color policy of design.md holds for the main keyboards.
"""
from __future__ import annotations

import ast
import asyncio
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS

from app.capture import handlers as capture_handlers
from app.lms.format import LOCAL_TZ
from app.lms.store import LmsStore
from app.routines import ui as routine_ui
from app.routines.model import BankScope, Routine, RoutineDraft, ScheduleSpec
from app.study import courses
from app.ui import ask_ui, capture_ui, copy, home, kit, lms_hub, nav, status_hub, study_hub
from tests.conftest import FakeBot, assert_keyboard_ok

APP = Path(__file__).resolve().parent.parent / "app"
KIT = APP / "ui" / "kit.py"
NOW = datetime(2025, 6, 9, 9, 0, tzinfo=LOCAL_TZ)


# --- source scan ----------------------------------------------------------------
def _style_offenders(path: Path) -> list[int]:
    """Lines where a button class is called with ``style=`` (comments and docstrings ignored)."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
            if name == "InlineKeyboardButton" and any(k.arg == "style" for k in node.keywords):
                lines.append(node.lineno)
    return lines


def test_style_only_set_in_kit() -> None:
    offenders = {}
    for path in APP.rglob("*.py"):
        if path == KIT:
            continue
        hits = _style_offenders(path)
        if hits:
            offenders[str(path.relative_to(APP.parent))] = hits
    assert not offenders, f"InlineKeyboardButton(style=...) outside kit.py: {offenders}"


def test_style_kwarg_text_only_goes_through_kit() -> None:
    """Every ``style=`` outside kit.py is an argument of ``kit.btn`` / ``btn``."""
    for path in APP.rglob("*.py"):
        if path == KIT:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and any(k.arg == "style" for k in node.keywords):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
                assert name == "btn", f"{path.name}:{node.lineno} passes style= to {name}"


def test_scan_detects_a_violation(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("from telegram import InlineKeyboardButton\nInlineKeyboardButton('a', callback_data='b', style='primary')\n")
    assert _style_offenders(bad) == [2]
    ok = tmp_path / "ok.py"
    ok.write_text('"""style=primary"""\n# style=danger\nx = 1\n')
    assert _style_offenders(ok) == []


# --- helpers --------------------------------------------------------------------
def styles(markup) -> dict[str, str | None]:
    return {b.text: getattr(b, "style", None) for row in markup.inline_keyboard for b in row}


def screen_markup(screen: nav.Screen):
    return kit.markup(screen.rows)


def _routine(status: str = "active") -> Routine:
    return Routine(
        id=7,
        name="Belajar pagi",
        kind="reminder",
        schedule=ScheduleSpec("daily", "Asia/Makassar", NOW.timetz().replace(tzinfo=None)),
        purpose="baca catatan",
        scope=BankScope("all"),
        status=status,
        next_run_at=NOW.astimezone(timezone.utc) + timedelta(hours=3),
    )


def _draft() -> RoutineDraft:
    r = _routine()
    return RoutineDraft(
        id="0123abcd", name=r.name, kind=r.kind, schedule=r.schedule, purpose=r.purpose, scope=r.scope
    )


# --- Property 2 on every builder --------------------------------------------------
def test_every_builder_obeys_layout_rules() -> None:
    boards = {}
    boards["home"] = screen_markup(home.home_screen())
    boards["commands"] = screen_markup(home.commands_screen())
    boards["answer"] = ask_ui.answer_keyboard("abcd1234", "Jawaban singkat. Kedua.")
    boards["answer_empty"] = ask_ui.answer_keyboard("abcd1234")
    boards["picker"], _ = ask_ui.picker_keyboard("abcd1234", ["bank-a", "bank-b"], "bank-a")
    boards["confirm"] = capture_ui.confirmation_markup(123, "notes/a.md")
    boards["confirm_nopath"] = capture_ui.confirmation_markup(123)
    boards["delete_confirm"] = capture_ui.delete_confirm_markup(123)
    boards["retry"] = capture_handlers.retry_markup(123)
    boards["quiz"] = study_hub.quiz_markup()
    boards["study_hub"] = screen_markup(study_hub.hub_screen(None))
    boards["snooze"] = screen_markup(lms_hub.snooze_menu_screen())
    boards["status"] = screen_markup(
        status_hub.status_screen("ok", "model", model_configured=True, quiet=False)
    )
    boards["status_quiet"] = screen_markup(
        status_hub.status_screen("ok", "model", model_configured=False, quiet=True)
    )
    _, rows = routine_ui.render_list([_routine("active"), _routine("paused")], NOW)
    boards["routine_list"] = routine_ui.to_inline_markup(rows)
    _, rows = routine_ui.render_list([], NOW)
    boards["routine_empty"] = routine_ui.to_inline_markup(rows)
    for status in ("active", "paused", "done"):
        _, rows = routine_ui.render_routine_card(_routine(status), NOW)
        boards[f"routine_card_{status}"] = routine_ui.to_inline_markup(rows)
    _, rows = routine_ui.render_draft_card(_draft(), NOW)
    boards["routine_draft"] = routine_ui.to_inline_markup(rows)
    _, rows = routine_ui.render_edit_menu(_routine())
    boards["routine_edit"] = routine_ui.to_inline_markup(rows)
    _, rows = routine_ui.render_delete_confirm(_routine())
    boards["routine_delete"] = routine_ui.to_inline_markup(rows)
    boards["failure"] = routine_ui.to_inline_markup([routine_ui.session_save_row("aq:f")])

    for name, board in boards.items():
        try:
            assert_keyboard_ok(board)
        except AssertionError as exc:  # name the builder
            raise AssertionError(f"{name}: {exc}") from exc


def test_course_picker_obeys_layout_rules() -> None:
    names = ["Algoritma dan Struktur Data", "Matematika Diskrit", "Basis Data"]
    course_list = NS(courses=[NS(name=n) for n in names], failed=False, complete=True)
    for purpose in ("ask", courses.HUB_PURPOSE):
        _, board = courses.build_picker(course_list, 0, None, purpose)
        for row in board.inline_keyboard:
            assert 1 <= len(row) <= 3
            for b in row:
                assert b.callback_data.isascii() and len(b.callback_data.encode()) <= 64
                assert getattr(b, "style", None) is None  # picker has no styled buttons


def test_lms_hub_screens_obey_layout_rules() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = LmsStore(os.path.join(tmp, "lms.db"))
        try:
            ctx = nav.UiContext(
                bot_data={"lms_sync": NS(store=store)},
                bot=FakeBot(),
                now=NOW.astimezone(timezone.utc),
                chat_id=42,
            )
            for build in (lms_hub.hub_screen, lms_hub.tugas_screen, lms_hub.jadwal_screen, lms_hub.materi_screen):
                assert_keyboard_ok(screen_markup(build(ctx)))
            hub = styles(screen_markup(lms_hub.hub_screen(ctx)))
            assert hub[copy.LMS_BTN_SYNC_NOW] == kit.PRIMARY
        finally:
            store.close()


# --- color policy ------------------------------------------------------------------
def test_color_policy() -> None:
    assert styles(ask_ui.answer_keyboard("abcd1234", "x"))[copy.ASK_BTN_CONTINUE] == kit.PRIMARY
    assert styles(capture_ui.confirmation_markup(1, "a.md"))[copy.DELETE] == kit.DANGER
    assert styles(capture_ui.delete_confirm_markup(1))[copy.YES_DELETE] == kit.DANGER
    assert styles(study_hub.quiz_markup())[copy.STUDY_BTN_QUIZ_AGAIN] == kit.PRIMARY

    _, rows = routine_ui.render_draft_card(_draft(), NOW)
    draft = styles(routine_ui.to_inline_markup(rows))
    assert draft[routine_ui.texts.ROUTINE_BUTTON_SAVE] == kit.PRIMARY
    assert draft[routine_ui.texts.ROUTINE_BUTTON_CANCEL] is None

    _, rows = routine_ui.render_routine_card(_routine("active"), NOW)
    card = styles(routine_ui.to_inline_markup(rows))
    assert card[routine_ui.texts.ROUTINE_BUTTON_DELETE] == kit.DANGER
    assert card[routine_ui.texts.ROUTINE_BUTTON_BACK] is None

    _, rows = routine_ui.render_delete_confirm(_routine())
    confirm = styles(routine_ui.to_inline_markup(rows))
    assert confirm[routine_ui.texts.ROUTINE_BUTTON_CONFIRM_DELETE] == kit.DANGER
    assert confirm[routine_ui.texts.ROUTINE_BUTTON_CANCEL] is None


def test_navigation_buttons_have_no_style() -> None:
    nav_labels = {copy.BACK, copy.MENU}
    boards = [
        screen_markup(home.commands_screen()),
        screen_markup(lms_hub.snooze_menu_screen()),
        screen_markup(study_hub.hub_screen(None)),
        capture_ui.delete_confirm_markup(1),
    ]
    for board in boards:
        for label, style in styles(board).items():
            if label in nav_labels:
                assert style is None, label
