"""/ask: grounded Q&A over read-only Hindsight recall."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterable, Literal, Sequence

from app import texts
from app.ui import copy
from app.ui.streaming import make_streamer
from app.ai.openrouter import AIUnavailable, OpenRouterRouter
from app.config import PROFILE_BANK
from app.memory import session_ui
from app.memory.history import Turn
from app.memory.hindsight import (
    BankNotAllowed,
    Fact,
    HindsightError,
    HindsightReader,
    is_valid_bank_id,
)
from app.store import LOCAL_TZ, to_local_iso
from app.telegram_format import (
    escape_html,
    render_ask_html,
    send_html_reply,
    split_telegram_html,
    strip_sumber_lines,
)

logger = logging.getLogger(__name__)

MAX_FACTS = 12
MAX_BANKS_PER_ASK = 12
MAX_FACTS_PER_BANK = 8
RECALL_MAX_TOKENS = 1024
RECALL_TIMEOUT_SECONDS = 8.0
RECALL_CONCURRENCY = 4
TELEGRAM_MAX_CHARS = 4096

_CMD_RE = re.compile(r"^/ask(?:@\w+)?(?:\s+|$)", re.IGNORECASE)
_BANK_RE = re.compile(
    r"^(?:@([A-Za-z0-9_.-]+)|bank:([A-Za-z0-9_.-]+)|#([A-Za-z0-9_.-]+))(?:\s+|$)",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class AskRequest:
    bank: str | None  # None -> bankless / auto-routed
    question: str


def parse_ask(text: str) -> AskRequest | None:
    """Parse ``/ask [@bank|bank:bank|#bank] <question>``.

    None means usage help is needed.
    """
    body = _CMD_RE.sub("", (text or "").strip(), count=1).strip()
    bank: str | None = None
    m = _BANK_RE.match(body)
    if m:
        bank = next(g for g in m.groups() if g)
        body = body[m.end() :].strip()
    if not body:
        return None
    return AskRequest(bank=bank, question=body)


def _normalize(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", (text or "").lower()).strip()


def match_banks(question: str, banks: Iterable[str]) -> list[str]:
    """Return banks whose slug or tokens appear in ``question``."""
    normalized = f" {_normalize(question)} "
    compact_q = normalized.replace(" ", "")
    matched: list[str] = []
    for bank in banks:
        if bank == PROFILE_BANK:
            continue
        slug = _normalize(bank)
        if not slug:
            continue
        compact = slug.replace(" ", "")
        parts = slug.split()
        if f" {slug} " in normalized or (compact and compact in compact_q):
            matched.append(bank)
            continue
        if len(parts) > 1 and all(f" {part} " in normalized for part in parts):
            matched.append(bank)
    return matched


def select_banks_for_question(
    question: str,
    available: Iterable[str],
    *,
    explicit: str | None = None,
) -> list[str]:
    """Choose banks for one ``/ask``. Always keeps ``personal`` in bankless mode."""
    banks = [b for b in available if is_valid_bank_id(b)]
    if explicit:
        return [explicit]

    selected: list[str] = [PROFILE_BANK]

    matched = match_banks(question, banks)
    if matched:
        selected.extend(matched)
    else:
        selected.extend(b for b in banks if b != PROFILE_BANK)

    # Preserve order, drop duplicates, keep the request bounded.
    ordered = list(dict.fromkeys(selected))
    if PROFILE_BANK in ordered:
        ordered.remove(PROFILE_BANK)
        ordered.insert(0, PROFILE_BANK)
    return ordered[:MAX_BANKS_PER_ASK]


def _facts_block(facts: list[tuple[str, Fact]]) -> str:
    return "\n".join(
        f"{i}. [{bank}] ({f.document_id or f.id}) {f.text}"
        for i, (bank, f) in enumerate(facts, 1)
    )


def _build_messages(
    question: str,
    facts: list[tuple[str, Fact]],
    history: Sequence[Turn] = (),
    standalone: str | None = None,
    extra_context: str = "",
) -> list[dict[str, str]]:
    block = _facts_block(facts)
    if extra_context:
        block = f"{block}\n\n{extra_context}" if block else extra_context
    rule = texts.ASK_LMS_RULE if extra_context else ""
    if not history and standalone is None:
        user = f"Pertanyaan: {question}\n\nFakta:\n{block}"
        return [
            {"role": "system", "content": texts.ASK_SYSTEM_PROMPT + rule},
            {"role": "user", "content": user},
        ]
    messages: list[dict[str, str]] = [
        {"role": "system", "content": texts.ASK_FOLLOWUP_SYSTEM_PROMPT + rule}
    ]
    for turn in history:
        messages.append({"role": "user", "content": turn.question})
        messages.append({"role": "assistant", "content": turn.answer})
    user = f"Pertanyaan lanjutan: {question}\n"
    if standalone:
        user += f"Diartikan sebagai: {standalone}\n"
    user += f"Fakta:\n{block}"
    messages.append({"role": "user", "content": user})
    return messages

def _source_banks(facts: list[tuple[str, Fact]]) -> list[str]:
    seen: list[str] = []
    for bank, _fact in facts:
        if bank and bank not in seen:
            seen.append(bank)
    return seen


MAX_NAMED_BANKS = 5


def no_results_notice(banks: Sequence[str]) -> str:
    """No-facts notice naming at most 5 searched banks, then ``dan N lainnya``."""
    unique = list(dict.fromkeys(banks))
    if not unique:
        return texts.ASK_NO_RESULTS
    names = ", ".join(unique[:MAX_NAMED_BANKS])
    extra = len(unique) - MAX_NAMED_BANKS
    if extra > 0:
        names = texts.ASK_BANKS_MORE.format(names=names, n=extra)
    return texts.ASK_NO_RESULTS_BANKS.format(banks=names)


def rank_facts(per_bank: list[tuple[str, list[Fact]]]) -> list[tuple[str, Fact]]:
    """Deduplicate and keep the top facts by relevance score."""
    scored: list[tuple[float, int, str, Fact]] = []
    for bank_index, (bank, facts) in enumerate(per_bank):
        for rank, fact in enumerate(facts[:MAX_FACTS_PER_BANK]):
            if not fact.text.strip():
                continue
            score = fact.score if fact.score is not None else 1.0 / (rank + 1)
            # Slightly prefer profile facts so identity questions stay grounded.
            if bank == PROFILE_BANK:
                score += 0.01
            scored.append((score, bank_index, bank, fact))
    scored.sort(key=lambda item: (-item[0], item[1]))

    merged: list[tuple[str, Fact]] = []
    seen_ids: set[tuple[str, str]] = set()
    seen_text: set[str] = set()
    for _, _, bank, fact in scored:
        id_key = (bank, fact.id)
        text_key = _normalize(fact.text)
        if id_key in seen_ids or (text_key and text_key in seen_text):
            continue
        seen_ids.add(id_key)
        if text_key:
            seen_text.add(text_key)
        merged.append((bank, fact))
        if len(merged) >= MAX_FACTS:
            break
    return merged


def split_telegram_text(text: str, limit: int = TELEGRAM_MAX_CHARS) -> list[str]:
    """Split a reply into Telegram-sized chunks without dropping content."""
    body = text or ""
    if len(body) <= limit:
        return [body] if body else [texts.ASK_NO_RESULTS]
    chunks: list[str] = []
    remaining = body
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return chunks or [texts.ASK_NO_RESULTS]


async def _discover_available(reader: HindsightReader) -> tuple[str, ...]:
    discover = getattr(reader, "discover_banks", None)
    if callable(discover):
        try:
            banks = await discover()
            return tuple(banks)
        except Exception as exc:  # noqa: BLE001 - discovery must not crash /ask
            logger.warning("bank discovery errored (%s)", type(exc).__name__)
    fallback = getattr(reader, "fallback_banks", None)
    if callable(fallback):
        try:
            return tuple(fallback())
        except Exception:  # noqa: BLE001
            pass
    return (PROFILE_BANK,)


async def _recall_bank(
    reader: HindsightReader,
    bank: str,
    question: str,
    semaphore: asyncio.Semaphore,
) -> tuple[str, list[Fact] | None]:
    """Recall one bank. ``None`` facts means the bank failed."""
    async with semaphore:
        try:
            facts = await asyncio.wait_for(
                reader.recall(bank, question, RECALL_MAX_TOKENS),
                timeout=RECALL_TIMEOUT_SECONDS,
            )
            return bank, list(facts)
        except BankNotAllowed:
            logger.info("skipping disallowed bank %s", bank)
            return bank, []
        except (HindsightError, asyncio.TimeoutError, Exception) as exc:  # noqa: BLE001
            logger.warning("recall failed for bank %s (%s)", bank, type(exc).__name__)
            return bank, None


@dataclass(frozen=True)
class Retrieval:
    status: Literal["ok", "bank_not_allowed", "hindsight_down", "no_results"]
    facts: list[tuple[str, Fact]]
    banks: list[str]


@dataclass(frozen=True)
class AskResult:
    reply: str  # rendered HTML or plain notice (what is sent)
    ok: bool  # True only for a real answer
    answer_markdown: str  # text stored in history; "" when not ok
    bank: str | None  # explicit bank from the command
    question: str = ""  # parsed question; "" when not ok


async def retrieve(
    question: str,
    reader: HindsightReader,
    *,
    explicit: str | None,
    default_banks: Iterable[str] | None = None,
) -> Retrieval:
    """Pick banks, recall them in parallel and rank the facts."""
    if explicit is not None:
        if not is_valid_bank_id(explicit):
            return Retrieval("bank_not_allowed", [], [])
        try:
            reader.assert_bank_allowed(explicit)
        except BankNotAllowed:
            return Retrieval("bank_not_allowed", [], [])
        banks = [explicit]
    else:
        available = await _discover_available(reader)
        if default_banks:
            # Tests or callers may still pass a static fallback list.
            available = tuple(dict.fromkeys([*available, *default_banks]))
        allowed: list[str] = []
        for bank in select_banks_for_question(question, available):
            try:
                reader.assert_bank_allowed(bank)
            except BankNotAllowed:
                continue
            allowed.append(bank)
        banks = allowed

    return await retrieve_banks(question, reader, banks)


async def retrieve_banks(
    question: str, reader: HindsightReader, banks: Sequence[str]
) -> Retrieval:
    """Recall the given (already allowed) banks in parallel and rank the facts.

    Shared by ``/ask`` and routines.
    """
    banks = list(banks)
    if not banks:
        return Retrieval("bank_not_allowed", [], [])

    semaphore = asyncio.Semaphore(RECALL_CONCURRENCY)
    results = await asyncio.gather(
        *(_recall_bank(reader, bank, question, semaphore) for bank in banks)
    )
    successes = [(bank, facts) for bank, facts in results if facts is not None]
    if not successes:
        return Retrieval("hindsight_down", [], banks)
    facts = rank_facts(successes)
    if not facts:
        return Retrieval("no_results", [], banks)
    return Retrieval("ok", facts, banks)


async def generate_answer(
    question: str,
    facts: list[tuple[str, Fact]],
    router: OpenRouterRouter,
    *,
    history: Sequence[Turn] = (),
    standalone: str | None = None,
    extra_context: str = "",
    on_delta=None,
) -> str:
    """Return the answer markdown. Raises AIUnavailable.

    ``on_delta`` (awaitable taking ``str | None``) turns on streaming through
    ``router.chat_stream``; ``None`` is its reset sentinel.
    """
    messages = _build_messages(question, facts, history, standalone, extra_context)
    if on_delta is not None and callable(getattr(router, "chat_stream", None)):
        result = await router.chat_stream(messages, on_delta)
    else:
        result = await router.chat(messages)
    answer = strip_sumber_lines((result.text or "").strip())
    if not answer:
        raise AIUnavailable("empty answer")
    return answer


_RETRIEVAL_NOTICES = {
    "bank_not_allowed": texts.ASK_BANK_NOT_ALLOWED,
    "hindsight_down": texts.ASK_HINDSIGHT_DOWN,
    "no_results": texts.ASK_NO_RESULTS,
}


def retrieval_notice(retrieval: Retrieval) -> str:
    """Plain notice for a retrieval that did not return facts."""
    if retrieval.status == "no_results":
        return no_results_notice(retrieval.banks)
    return _RETRIEVAL_NOTICES[retrieval.status]


async def run_ask(
    text: str,
    reader: HindsightReader,
    router: OpenRouterRouter,
    default_banks: Iterable[str] | None = None,
    lms_context: Callable[[str], str] | None = None,
    streamer=None,
) -> AskResult:
    """Run one ``/ask`` and describe the outcome.

    ``lms_context`` maps the question to a deterministic LMS block ("" when the
    question is not about LMS). The block is added to the prompt, no extra LLM call.
    """
    req = parse_ask(text)
    if req is None:
        return AskResult(texts.ASK_USAGE, False, "", None)

    try:
        if streamer is not None:
            await streamer.start()
            await streamer.status(copy.STREAM_STATUS_SEARCHING)
        retrieval = await retrieve(
            req.question, reader, explicit=req.bank, default_banks=default_banks
        )
        extra = lms_context(req.question) if lms_context is not None else ""
        if retrieval.status != "ok":
            if not (extra and retrieval.status in ("no_results", "hindsight_down")):
                return AskResult(retrieval_notice(retrieval), False, "", req.bank)

        if streamer is not None:
            await streamer.status(copy.STREAM_STATUS_COMPOSING)
        try:
            answer = await generate_answer(
                req.question,
                retrieval.facts,
                router,
                extra_context=extra,
                on_delta=streamer.on_delta if streamer is not None else None,
            )
        except AIUnavailable:
            return AskResult(texts.ASK_AI_UNAVAILABLE, False, "", req.bank)
    finally:
        if streamer is not None:
            await streamer.finish()

    reply = render_ask_html(answer, _source_banks(retrieval.facts))
    return AskResult(reply, True, answer, req.bank, req.question)


async def answer_question(
    text: str,
    reader: HindsightReader,
    router: OpenRouterRouter,
    default_banks: Iterable[str] | None = None,
) -> str:
    """Return the reply text for an ``/ask`` message."""
    return (await run_ask(text, reader, router, default_banks)).reply


def lms_context_provider(bot_data) -> Callable[[str], str] | None:
    """Build the question -> LMS block function, or None when LMS is disabled."""
    sync = bot_data.get("lms_sync")
    if sync is None:
        return None
    clock = bot_data.get("clock")

    def provide(question: str) -> str:
        from app.lms import views  # local import keeps /ask usable without LMS

        if not views.is_lms_question(question):
            return ""
        try:
            now = clock.now() if clock is not None else datetime.now(LOCAL_TZ)
            return views.build_ask_context(sync.store, now)
        except Exception as exc:  # noqa: BLE001 - LMS context is optional
            logger.error("lms ask context failed (%s)", type(exc).__name__)
            return ""

    return provide


def _hint_html() -> str:
    hint = texts.SESSION_FIRST_ANSWER_HINT.strip().strip("_").strip()
    return f"<i>{escape_html(hint)}</i>"


async def send_answer(
    message,
    reply_html: str,
    *,
    markup=None,
    hint: bool = False,
) -> list[int]:
    """Send an answer as a reply to ``message``; return the sent message ids.

    The first chunk quotes the question. ``markup`` goes on the last chunk only.
    ``hint`` appends the first-answer hint line once, to the last chunk.
    """
    chunks = (
        [reply_html] if len(reply_html) <= TELEGRAM_MAX_CHARS else split_telegram_html(reply_html)
    )
    if hint:
        hint_html = _hint_html()
        if len(chunks[-1]) + 2 + len(hint_html) <= TELEGRAM_MAX_CHARS:
            chunks[-1] = f"{chunks[-1]}\n\n{hint_html}"
        else:
            chunks.append(hint_html)
    message_ids: list[int] = []
    for index, chunk in enumerate(chunks):
        kwargs: dict = {}
        if index == 0:
            kwargs["do_quote"] = True
        if markup is not None and index == len(chunks) - 1:
            kwargs["reply_markup"] = markup
        try:
            sent = await send_html_reply(message.reply_text, chunk, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.error("failed to send answer (%s)", type(exc).__name__)
            break
        mid = getattr(sent, "message_id", None)
        if isinstance(mid, int):
            message_ids.append(mid)
    return message_ids


async def ask_command(update, context) -> None:  # telegram.Update, ContextTypes
    """Telegram handler for ``/ask``. Expects ``hindsight`` and ``router`` in bot_data."""
    message = update.effective_message
    if message is None:
        return
    await ask_question(update, context, message.text or "")


async def ask_question(update, context, text: str) -> None:
    """Run the ``/ask`` pipeline for ``text`` and reply to ``update.effective_message``.

    ``text`` is parsed like a command body (``[@bank] <question>``, an optional leading
    ``/ask`` is ignored). Shared by ``ask_command`` and the Home_Card ask prompt.
    """
    message = update.effective_message
    if message is None:
        return
    bot_data = context.application.bot_data
    streamer = make_streamer(
        bot_data, session_ui.get_bot(context, message), getattr(message, "chat_id", None)
    )
    result = await run_ask(
        text or "",
        bot_data["hindsight"],
        bot_data["router"],
        lms_context=lms_context_provider(bot_data),
        streamer=streamer,
    )

    if not result.ok:
        # Notices keep the existing session unchanged (Requirement 21.3).
        for chunk in split_telegram_text(result.reply):
            try:
                await message.reply_text(chunk, do_quote=True)
            except Exception as exc:  # noqa: BLE001
                logger.error("failed to send /ask notice (%s)", type(exc).__name__)
                break
        return

    store = bot_data.get("store")
    settings = bot_data.get("settings")
    bot = session_ui.get_bot(context, message)
    chat_id = getattr(message, "chat_id", None)

    previous_last: int | None = None
    if store is not None and settings is not None:
        try:
            previous = store.get_ask_session(
                datetime.now(LOCAL_TZ), settings.followup_idle_minutes
            )
            if previous is not None:
                previous_last = store.last_answer_message_id(previous.session_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("failed to read previous session (%s)", type(exc).__name__)

    message_ids = await send_answer(message, result.reply, hint=True)
    if not (message_ids and store is not None and settings is not None):
        return
    try:
        qid = getattr(message, "message_id", None)
        session = store.open_ask_session(
            result.bank,
            result.question,
            result.answer_markdown,
            message_ids,
            to_local_iso(datetime.now(LOCAL_TZ)),
            settings.followup_max_turns,
            question_message_id=qid if isinstance(qid, int) else None,
        )
    except Exception as exc:  # noqa: BLE001 - the answer was already sent
        logger.error("failed to open ask session (%s)", type(exc).__name__)
        return
    await session_ui.attach_buttons(
        bot,
        chat_id,
        message_ids[-1],
        session_ui.answer_markup(session.session_id, result.answer_markdown),
    )
    if previous_last is not None and previous_last != message_ids[-1]:
        await session_ui.strip_buttons(bot, chat_id, previous_last)