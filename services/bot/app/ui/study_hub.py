"""Study hub (``nv:st``) and the buttons on the quiz message (``sq:``).

Callback data owned here:

- ``nv:st``  the Study hub Screen (edited in place by ``nv_callback``).
- ``sq:r``   hub: refresher, same pipeline as ``/refresher``.
- ``sq:n``   hub ``Kuis`` and quiz message ``Kuis Lagi``: same pipeline as ``/quiz``.
- ``sq:p``   hub ``Pilih Matkul``: edits the hub into the existing ``mk:`` picker with
  purpose ``h``. Choosing a course (see ``courses.matkul_callback``) sets the scope and
  edits the message back into the hub. The picker also has ``Kembali`` -> ``nv:st``.
- ``sq:m``   quiz message ``Ganti Matkul``: sends the picker (purpose ``q``) as a new
  message, so the quiz stays visible. Choosing a course sends a new quiz.
- ``sq:a``   quiz message ``Lihat Jawaban``: replies with the HTML-escaped expected
  answer as a new message. It never calls ``mark_quiz_answered``. It is stale (toast,
  nothing changes) unless the tapped message is the active quiz message.

One tap gives exactly one ``answerCallbackQuery``. For ``sq:r``/``sq:n`` the hub is
left as it is: the query is answered at once with a short "preparing" toast, then the
study command runs and sends its result as a NEW message. ``sq:n`` and ``sq:m`` are not
stale-checked: they do not depend on which quiz the tapped message was.

Logs hold exception type names only.
"""
from __future__ import annotations

import logging
from typing import Any

from telegram.error import BadRequest

from app.study import courses
from app.study.courses import Scope, get_scope
from app.telegram_format import escape_html
from app.ui import copy, kit
from app.ui.nav import Screen, UiContext, screen

log = logging.getLogger(__name__)

SQ_PREFIX = "sq:"
SQ_PATTERN = r"^sq:"

SQ_NEXT = "n"
SQ_CHANGE = "m"
SQ_ANSWER = "a"
SQ_REFRESHER = "r"
SQ_PICK = "p"


def _sq(action: str) -> str:
    return f"{SQ_PREFIX}{action}"


# --- keyboards and screens (pure) ---------------------------------------------
def quiz_markup() -> Any:
    """Keyboard attached to a quiz message: next quiz, change course, show answer."""
    return kit.markup(
        [
            [
                kit.btn(copy.STUDY_BTN_QUIZ_AGAIN, _sq(SQ_NEXT), style=kit.PRIMARY),
                kit.btn(copy.STUDY_BTN_CHANGE, _sq(SQ_CHANGE)),
            ],
            [kit.btn(copy.STUDY_BTN_SHOW_ANSWER, _sq(SQ_ANSWER))],
        ]
    )


def hub_screen(scope: Scope | None) -> Screen:
    """Title, current scope and the three study buttons."""
    label = scope.label if scope is not None else copy.STUDY_HUB_SCOPE_NONE
    text = (
        f"<b>{copy.STUDY_HUB_TITLE}</b>\n"
        f"{copy.STUDY_HUB_SCOPE.format(label=escape_html(label))}\n"
        f"<i>{copy.STUDY_HUB_NOTE}</i>"
    )
    rows = [
        [
            kit.btn(copy.STUDY_BTN_REFRESHER, _sq(SQ_REFRESHER)),
            kit.btn(copy.STUDY_BTN_QUIZ, _sq(SQ_NEXT)),
        ],
        [kit.btn(copy.STUDY_BTN_PICK, _sq(SQ_PICK))],
        [kit.btn(copy.BACK, kit.nv("h"))],
    ]
    return Screen(text, rows)


@screen("st")
async def _hub_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    return hub_screen(get_scope(ctx.bot_data["store"]))


# --- callback -------------------------------------------------------------------
class _Once:
    """Wraps a callback query so that ``answer`` reaches Telegram at most once."""

    def __init__(self, query: Any) -> None:
        self.query = query
        self.done = False

    async def answer(self, text: str | None = None) -> None:
        if self.done:
            return
        self.done = True
        try:
            await self.query.answer(text) if text else await self.query.answer()
        except Exception as exc:  # noqa: BLE001 - e.g. query too old
            log.warning("sq answer failed: %s", type(exc).__name__)


async def _show_answer(once: _Once, store: Any) -> None:
    query = once.query
    quiz = store.get_active_quiz()
    message = getattr(query, "message", None)
    message_id = getattr(message, "message_id", None)
    if quiz is None or message is None or quiz.quiz_message_id != message_id:
        await once.answer(copy.STALE_BUTTON)
        return
    await once.answer()
    await message.reply_text(
        copy.STUDY_ANSWER_REVEAL.format(answer=escape_html(quiz.expected_answer)),
        parse_mode="HTML",
    )


async def _open_hub_picker(query: Any, data: Any) -> None:
    """Edit the hub message into the course picker (purpose ``h``)."""
    course_list = await courses.load_course_list(data["settings"], data["hindsight"])
    text, markup = courses.build_picker(
        course_list, 0, get_scope(data["store"]), courses.HUB_PURPOSE
    )
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


async def sq_callback(update: Any, context: Any) -> None:
    """Handle ``sq:`` taps. Answers the query exactly once and never raises."""
    query = getattr(update, "callback_query", None)
    if query is None:
        return
    once = _Once(query)
    try:
        action = (query.data or "")[len(SQ_PREFIX) :]
        data = context.application.bot_data
        if action == SQ_ANSWER:
            await _show_answer(once, data["store"])
        elif action in (SQ_NEXT, SQ_REFRESHER):
            await once.answer(copy.STUDY_PREPARING)
            from app.study import refresher  # lazy: refresher imports this module

            await refresher._command(update, context, quiz_only=(action == SQ_NEXT))
        elif action == SQ_CHANGE:
            await once.answer()
            await courses.send_picker(update, context, "q")
        elif action == SQ_PICK:
            await once.answer()
            await _open_hub_picker(query, data)
        else:
            await once.answer(copy.UNKNOWN_BUTTON)
    except Exception as exc:  # noqa: BLE001 - a callback handler must not raise
        log.warning("sq_callback failed: %s", type(exc).__name__)
        await once.answer(copy.BUTTON_ERROR)
