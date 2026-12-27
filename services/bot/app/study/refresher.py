"""/refresher, /quiz, scheduled job and answer grading.

This part: concept selection with rotation (Requirement 9.3).
"""

from __future__ import annotations

import json
import logging
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from telegram import Bot, Update
from telegram.ext import ContextTypes

from app import texts
from app.ai.openrouter import AIUnavailable, OpenRouterRouter
from app.config import COURSES_BANK
from app.memory.hindsight import BankNotAllowed, Fact, HindsightError, HindsightReader
from app.store import LOCAL_TZ, ActiveQuiz, Store, to_local_iso
from app.study.courses import ALL_SCOPE, Scope, get_scope, in_matkul, is_hidden_doc
from app.telegram_format import reply_llm_markdown
from app.ui.study_hub import quiz_markup

logger = logging.getLogger(__name__)

# bot_data keys used by the command handlers (set in main.py)
BOT_DATA_STORE = "store"
BOT_DATA_ROUTER = "router"
BOT_DATA_HINDSIGHT = "hindsight"
BOT_DATA_CHAT_ID = "allowed_user_id"

STUDY_BANK = COURSES_BANK
PAGE_SIZE = 100
MAX_POOL = 3000  # safety cap on memories loaded per selection
PICK_COUNT = 6  # candidate facts sent to the router
MIN_FRESH = 4  # reset history when fewer unused candidates remain
HISTORY_DAYS = 30


async def load_candidates(
    reader: HindsightReader, bank_id: str = STUDY_BANK
) -> list[Fact]:
    """Page through `memories/list` and return facts that have an ID and text."""
    facts: dict[str, Fact] = {}
    offset = 0
    while offset < MAX_POOL:
        page = await reader.list_memories(bank_id, PAGE_SIZE, offset)
        for fact in page:
            if fact.id and fact.text.strip() and not is_hidden_doc(fact.document_id or ""):
                facts.setdefault(fact.id, fact)
        if len(page) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    return list(facts.values())


async def select_concepts(
    reader: HindsightReader,
    store: Store,
    *,
    bank_id: str = STUDY_BANK,
    count: int = PICK_COUNT,
    history_days: int = HISTORY_DAYS,
    now: datetime | None = None,
    rng: random.Random | None = None,
    scope: Scope | None = None,
) -> list[Fact]:
    """Pick up to `count` facts not used within `history_days`.

    If fewer than MIN_FRESH unused facts remain, the bank's history is reset and
    the whole pool becomes eligible again. Returns [] when the bank has no
    material. Does NOT record usage; call `store.record_study_use` after the
    refresher is actually sent.

    Hindsight errors (HindsightError, BankNotAllowed) propagate to the caller.
    """
    pool = await load_candidates(reader, bank_id)
    matkul_scope = scope is not None and scope.kind == "matkul" and bool(scope.name)
    if matkul_scope:
        pool = [f for f in pool if in_matkul(f.document_id, scope.name)]
    if not pool:
        return []

    moment = now or datetime.now(LOCAL_TZ)
    since = to_local_iso(moment - timedelta(days=history_days))
    pool_ids = {f.id for f in pool}
    used = store.recent_study_ids(bank_id, since) & pool_ids
    fresh = [f for f in pool if f.id not in used]

    if len(fresh) < min(MIN_FRESH, len(pool)):
        logger.info("study pool exhausted for %s; resetting history", bank_id)
        if matkul_scope:
            store.reset_study_history_for(bank_id, list(pool_ids))
        else:
            store.reset_study_history(bank_id)
        fresh = pool

    return (rng or random).sample(fresh, min(count, len(fresh)))


# ----------------------------------------------------------------------
# /refresher and /quiz (Requirements 9.2, 9.4, 9.5, 9.8, 9.9)
# ----------------------------------------------------------------------

_DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
)
SUMMARY_FALLBACK_CHARS = 160


@dataclass(frozen=True)
class Quiz:
    question: str
    expected_answer: str


@dataclass(frozen=True)
class StudyMaterial:
    concepts: list[tuple[str, str]]  # (title, summary)
    quiz: Quiz | None


def format_date_id(moment: datetime) -> str:
    m = moment.astimezone(LOCAL_TZ)
    return f"{_DAYS[m.weekday()]}, {m.day} {_MONTHS[m.month - 1]} {m.year}"


def parse_study_json(text: str, *, need_concepts: bool) -> StudyMaterial | None:
    """Parse the router reply. Returns None if unusable."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    elif not cleaned.startswith("{"):
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    try:
        data: Any = json.loads(cleaned)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None

    quiz_raw = data.get("quiz")
    if not isinstance(quiz_raw, dict):
        return None
    question = quiz_raw.get("question")
    answer = quiz_raw.get("expected_answer")
    if not (isinstance(question, str) and question.strip()):
        return None
    if not (isinstance(answer, str) and answer.strip()):
        return None
    quiz = Quiz(question.strip(), answer.strip())

    concepts: list[tuple[str, str]] = []
    if need_concepts:
        raw = data.get("concepts")
        if not isinstance(raw, list):
            return None
        for item in raw:
            if not isinstance(item, dict):
                continue
            title, summary = item.get("title"), item.get("summary")
            if isinstance(title, str) and isinstance(summary, str) and title.strip():
                concepts.append((title.strip(), summary.strip()))
        if not concepts:
            return None
        concepts = concepts[:3]
    return StudyMaterial(concepts, quiz)


def _facts_prompt(facts: list[Fact]) -> str:
    return "\n".join(f"{i}. {f.text.strip()}" for i, f in enumerate(facts, 1))


async def generate_material(
    router: OpenRouterRouter, facts: list[Fact], *, quiz_only: bool
) -> StudyMaterial | None:
    """Ask the router for JSON; retry once on parse failure.

    Raises AIUnavailable if the router fails. Returns None if both replies are
    unparseable.
    """
    system = texts.STUDY_QUIZ_SYSTEM_PROMPT if quiz_only else texts.STUDY_SYSTEM_PROMPT
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": _facts_prompt(facts)},
    ]
    for _ in range(2):
        result = await router.chat(messages, temperature=0.4, max_tokens=900)
        material = parse_study_json(result.text, need_concepts=not quiz_only)
        if material is not None:
            return material
        logger.warning("study JSON parse failed (model=%s)", result.model)
    return None


def _fallback_concepts(facts: list[Fact]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for fact in facts[:3]:
        text = " ".join(fact.text.split())
        if len(text) > SUMMARY_FALLBACK_CHARS:
            text = text[: SUMMARY_FALLBACK_CHARS - 1].rstrip() + "…"
        out.append((text, ""))
    return out


def render_refresher(
    moment: datetime,
    concepts: list[tuple[str, str]],
    quiz: Quiz | None,
    scope_label: str | None = None,
    header_suffix: str = "",
) -> str:
    lines = [texts.STUDY_REFRESHER_HEADER.format(date=format_date_id(moment)) + header_suffix]
    if scope_label:
        lines.append(texts.STUDY_SCOPE_LINE.format(label=scope_label))
    lines.append("")
    for i, (title, summary) in enumerate(concepts, 1):
        lines.append(f"{i}. {title} — {summary}" if summary else f"{i}. {title}")
    if quiz is not None:
        lines += [
            "",
            texts.STUDY_QUIZ_LINE.format(question=quiz.question),
            texts.STUDY_ANSWER_HINT,
        ]
    return "\n".join(lines)


def render_quiz(quiz: Quiz, scope_label: str | None = None) -> str:
    lines = []
    if scope_label:
        lines.append(texts.STUDY_SCOPE_LINE.format(label=scope_label))
    lines += [texts.STUDY_QUIZ_LINE.format(question=quiz.question), texts.STUDY_ANSWER_HINT]
    return "\n".join(lines)


def _sources(facts: list[Fact]) -> list[str]:
    seen: list[str] = []
    for f in facts:
        ref = f"{STUDY_BANK} · {f.document_id or f.id}"
        if ref not in seen:
            seen.append(ref)
    return seen


async def send_study(
    bot: Bot,
    chat_id: int,
    store: Store,
    reader: HindsightReader,
    router: OpenRouterRouter,
    *,
    quiz_only: bool = False,
    now: datetime | None = None,
    rng: random.Random | None = None,
    scope: Scope | None = None,
    header_suffix: str = "",
) -> str:
    """Select concepts, generate, send, then record state.

    Returns one of: "sent", "no_material", "hindsight_error", "ai_unavailable".
    Never raises for expected failures, so the scheduler can log and skip.
    Telegram errors propagate.
    """
    moment = now or datetime.now(LOCAL_TZ)
    try:
        facts = await select_concepts(
            reader, store, now=moment, rng=rng, scope=scope
        )
    except (HindsightError, BankNotAllowed) as exc:
        logger.warning("study: Hindsight unavailable (%s)", type(exc).__name__)
        return "hindsight_error"
    if not facts:
        return "no_material"
    label = scope.label if scope is not None else None

    try:
        material = await generate_material(router, facts, quiz_only=quiz_only)
    except AIUnavailable:
        logger.warning("study: AI unavailable")
        return "ai_unavailable"

    if material is None:
        if quiz_only:
            return "ai_unavailable"
        # Plain refresher without a stored quiz (design: fallback after retry).
        text = render_refresher(
            moment, _fallback_concepts(facts), None, label, header_suffix
        )
        await bot.send_message(chat_id=chat_id, text=text)
    else:
        text = (
            render_quiz(material.quiz, label)
            if quiz_only
            else render_refresher(
                moment, material.concepts, material.quiz, label, header_suffix
            )
        )
        sent = await bot.send_message(
            chat_id=chat_id, text=text, reply_markup=quiz_markup()
        )
        assert material.quiz is not None
        store.set_active_quiz(
            sent.message_id,
            material.quiz.question,
            material.quiz.expected_answer,
            _sources(facts),
            to_local_iso(moment),
        )

    store.record_study_use(STUDY_BANK, [f.id for f in facts], to_local_iso(moment))
    return "sent"


_FAILURE_TEXTS = {
    "no_material": texts.STUDY_NO_MATERIAL,
    "hindsight_error": texts.STUDY_HINDSIGHT_DOWN,
    "ai_unavailable": texts.STUDY_AI_UNAVAILABLE,
}


async def send_scheduled_refresher(
    bot: Bot,
    chat_id: int,
    store: Store,
    reader: HindsightReader,
    router: OpenRouterRouter,
    header_suffix: str = "",
) -> str:
    """Scheduler entry point (Req 9.1/9.10, 12.1-12.5): follows the Active Matkul.

    No Active Matkul means Semua Matkul; if the Active Matkul has no material,
    retries once with Semua Matkul. Never shows the picker. Logs and skips on
    any failure.
    """
    try:
        scope = get_scope(store) or ALL_SCOPE
        status = await send_study(
            bot, chat_id, store, reader, router, scope=scope, header_suffix=header_suffix
        )
        if status == "no_material" and scope.kind == "matkul":
            logger.info("scheduled refresher: no material in %s; using all", scope.name)
            status = await send_study(
                bot, chat_id, store, reader, router, scope=ALL_SCOPE,
                header_suffix=header_suffix,
            )
    except Exception:  # noqa: BLE001 - a job must never crash the scheduler
        logger.exception("scheduled refresher failed")
        return "error"
    if status != "sent":
        logger.warning("scheduled refresher skipped: %s", status)
    return status


# ----------------------------------------------------------------------
# Answer grading (Requirements 9.6, 9.7)
# ----------------------------------------------------------------------

def is_quiz_reply(message: Any, store: Store) -> bool:
    """True if `message` replies to the active quiz message."""
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return False
    quiz = store.get_active_quiz()
    return quiz is not None and quiz.quiz_message_id == reply.message_id


async def grade_answer(router: OpenRouterRouter, quiz: ActiveQuiz, answer: str) -> str:
    """Return the verdict text. Raises AIUnavailable."""
    messages = [
        {"role": "system", "content": texts.STUDY_GRADE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": texts.STUDY_GRADE_USER.format(
                question=quiz.question,
                expected=quiz.expected_answer,
                answer=answer,
            ),
        },
    ]
    result = await router.chat(messages, temperature=0.2, max_tokens=300)
    return result.text.strip()


async def _answer(update: Update, context: ContextTypes.DEFAULT_TYPE, answer: str) -> None:
    message = update.effective_message
    if message is None:
        return
    data = context.application.bot_data
    store: Store = data[BOT_DATA_STORE]
    quiz = store.get_active_quiz()
    if quiz is None or quiz.answered_at is not None:
        await message.reply_text(texts.STUDY_NO_ACTIVE_QUIZ)
        return
    try:
        verdict = await grade_answer(data[BOT_DATA_ROUTER], quiz, answer)
    except AIUnavailable:
        logger.warning("quiz grading: AI unavailable")
        await message.reply_text(texts.STUDY_AI_UNAVAILABLE)
        return
    if not verdict:
        await message.reply_text(texts.STUDY_AI_UNAVAILABLE)
        return
    store.mark_quiz_answered(to_local_iso(datetime.now(LOCAL_TZ)))
    await reply_llm_markdown(message, verdict)


async def jawab_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """`/jawab <answer>`."""
    message = update.effective_message
    if message is None:
        return
    store: Store = context.application.bot_data[BOT_DATA_STORE]
    quiz = store.get_active_quiz()
    if quiz is None or quiz.answered_at is not None:
        await message.reply_text(texts.STUDY_NO_ACTIVE_QUIZ)
        return
    answer = " ".join(context.args or []).strip()
    if not answer:
        await message.reply_text(texts.STUDY_ANSWER_EMPTY)
        return
    await _answer(update, context, answer)


async def quiz_reply_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply to the active quiz message (routed by app.dispatch)."""
    message = update.effective_message
    if message is None or not message.text:
        return
    await _answer(update, context, message.text.strip())


async def _command(update: Update, context: ContextTypes.DEFAULT_TYPE, quiz_only: bool) -> None:
    message = update.effective_message
    if message is None:
        return
    # lazy import: courses imports this module lazily too (avoid cycles)
    from app.study import courses

    data = context.application.bot_data
    store: Store = data[BOT_DATA_STORE]
    purpose = "q" if quiz_only else "r"
    scope = courses.get_scope(store)
    if scope is None:
        await courses.send_picker(update, context, purpose)
        return
    status = await send_study(
        context.bot,
        message.chat_id,
        store,
        data[BOT_DATA_HINDSIGHT],
        data[BOT_DATA_ROUTER],
        quiz_only=quiz_only,
        scope=scope,
    )
    if status == "sent":
        return
    if status == "no_material" and scope.kind == "matkul":
        empty = texts.STUDY_MATKUL_EMPTY.format(label=scope.label)
        try:
            course_list = await courses.load_course_list(
                data["settings"], data[BOT_DATA_HINDSIGHT]
            )
            if courses.has_pending_files(course_list, scope.name or ""):
                empty += "\n" + texts.STUDY_MATKUL_PENDING.format(label=scope.label)
        except Exception:  # noqa: BLE001 - pending wording is optional
            logger.warning("pending check failed", exc_info=True)
        await message.reply_text(empty)
        await courses.send_picker(update, context, purpose)
        return
    await message.reply_text(_FAILURE_TEXTS[status])


async def refresher_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _command(update, context, quiz_only=False)


async def quiz_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _command(update, context, quiz_only=True)
