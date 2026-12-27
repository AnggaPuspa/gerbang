"""Unit tests for app/memory/ask.py. Validates bankless /ask and isolation."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import texts
from app.ai.openrouter import AIUnavailable
from app.memory import ask
from app.memory.hindsight import BankNotAllowed, Fact, HindsightError


class FakeReader:
    def __init__(
        self,
        data=None,
        allowed=None,
        discovered=None,
        error=None,
        errors=None,
        auto=True,
    ):
        self.data = data or {}
        self.allowed = set(allowed) if allowed is not None else None
        self.discovered = tuple(discovered) if discovered is not None else None
        self.error = error
        self.errors = errors or {}
        self.auto = auto
        self.calls = []
        self.discover_calls = 0

    def assert_bank_allowed(self, bank):
        if self.allowed is not None and bank not in self.allowed and bank != "personal":
            raise BankNotAllowed(bank)
        if not self.auto and self.allowed is not None and bank not in self.allowed:
            if bank != "personal":
                raise BankNotAllowed(bank)

    async def discover_banks(self):
        self.discover_calls += 1
        if self.discovered is not None:
            return self.discovered
        if self.allowed is not None:
            return tuple(self.allowed)
        return ("personal", "courses", "app-alpha")

    def fallback_banks(self):
        return ("personal",)

    async def recall(self, bank, query, max_tokens=2048):
        self.calls.append((bank, query))
        if bank in self.errors:
            raise self.errors[bank]
        if self.error:
            raise self.error
        return self.data.get(bank, [])


class FakeRouter:
    def __init__(self, text="Jawaban singkat.", error=None):
        self.text = text
        self.error = error
        self.messages = None

    async def chat(self, messages, **kw):
        self.messages = messages
        if self.error:
            raise self.error
        return SimpleNamespace(text=self.text)


def run(text, reader, router):
    return asyncio.run(ask.answer_question(text, reader, router))


# --- parsing ---

def test_parse_plain_question():
    assert ask.parse_ask("/ask apa itu ERD?") == ask.AskRequest(None, "apa itu ERD?")


def test_parse_siapa_saya():
    assert ask.parse_ask("/ask siapa saya") == ask.AskRequest(None, "siapa saya")


def test_parse_bank_prefix_hash_compat():
    assert ask.parse_ask("/ask #courses jelaskan ERD") == ask.AskRequest(
        "courses", "jelaskan ERD"
    )


def test_parse_at_bank_override():
    assert ask.parse_ask("/ask @app-alpha gimana progres?") == ask.AskRequest(
        "app-alpha", "gimana progres?"
    )


def test_parse_bank_colon_override():
    assert ask.parse_ask("/ask bank:app-alpha gimana progres?") == ask.AskRequest(
        "app-alpha", "gimana progres?"
    )


def test_parse_botname_suffix():
    assert ask.parse_ask("/ask@MyBot #notes halo") == ask.AskRequest("notes", "halo")


@pytest.mark.parametrize(
    "t",
    ["/ask", "/ask   ", "/ask@MyBot", "/ask #notes", "/ask @app-alpha", "/ask bank:x", "", None],
)
def test_parse_empty_returns_none(t):
    assert ask.parse_ask(t) is None


def test_empty_returns_usage():
    assert run("/ask", FakeReader(), FakeRouter()) == texts.ASK_USAGE


# --- bank selection ---

def test_disallowed_bank():
    reader = FakeReader(allowed=("notes", "courses"), auto=False)
    assert run("/ask #secret apa?", reader, FakeRouter()) == texts.ASK_BANK_NOT_ALLOWED
    assert reader.calls == []


def test_bankless_discovers_and_queries_personal():
    reader = FakeReader(
        discovered=("personal", "courses", "app-alpha"),
        data={"personal": [Fact("1", "Nama saya Budi")]},
    )
    run("/ask siapa saya", reader, FakeRouter())
    banks = [b for b, _ in reader.calls]
    assert "personal" in banks
    assert reader.discover_calls == 1


def test_query_routes_to_matching_project_bank():
    reader = FakeReader(discovered=("personal", "courses", "app-alpha", "wiki-beta"))
    run("/ask gimana progres app-alpha?", reader, FakeRouter())
    banks = [b for b, _ in reader.calls]
    assert banks[0] == "personal" or "personal" in banks
    assert "app-alpha" in banks
    assert "wiki-beta" not in banks
    assert "courses" not in banks


def test_courses_tokens_match_bank():
    reader = FakeReader(discovered=("personal", "courses", "app-alpha"))
    run("/ask courses minggu ini", reader, FakeRouter())
    banks = [b for b, _ in reader.calls]
    assert "courses" in banks
    assert "app-alpha" not in banks


def test_unmatched_query_searches_discovered_banks():
    reader = FakeReader(discovered=("personal", "courses", "app-alpha"))
    run("/ask projek apa yang lagi jalan?", reader, FakeRouter())
    assert sorted(b for b, _ in reader.calls) == ["app-alpha", "courses", "personal"]


def test_explicit_bank_only():
    reader = FakeReader(discovered=("personal", "app-alpha"))
    run("/ask @app-alpha apa?", reader, FakeRouter())
    assert [b for b, _ in reader.calls] == ["app-alpha"]


def test_missing_bank_404_does_not_fail_ask():
    reader = FakeReader(
        discovered=("personal", "notes", "courses"),
        data={"personal": [Fact("1", "Nama saya Budi", score=0.9)]},
        errors={"notes": HindsightError("HTTP 404")},
    )
    router = FakeRouter()
    out = run("/ask siapa saya", reader, router)
    assert out.startswith("Jawaban singkat.")
    assert router.messages is not None
    assert "Nama saya Budi" in router.messages[1]["content"]


def test_partial_timeout_still_answers():
    reader = FakeReader(
        discovered=("personal", "app-alpha"),
        data={"personal": [Fact("1", "Budi")]},
        errors={"app-alpha": TimeoutError("slow")},
    )
    out = run("/ask siapa saya", reader, FakeRouter())
    assert out.startswith("Jawaban singkat.")


# --- results / grounding ---

def test_no_results_does_not_call_ai():
    router = FakeRouter()
    assert run("/ask apa?", FakeReader(discovered=("personal",)), router) == texts.ASK_NO_RESULTS_BANKS.format(banks="personal")
    assert router.messages is None


def test_prompt_contains_facts_bank_and_source():
    reader = FakeReader(
        discovered=("personal", "courses"),
        data={
            "courses": [Fact("1", "Normalisasi mengurangi redundansi", "drive:courses/basis-data.pdf")],
            "personal": [Fact("2", "Catatan ERD")],
        },
    )
    router = FakeRouter()
    run("/ask apa itu normalisasi?", reader, router)
    assert router.messages[0] == {"role": "system", "content": texts.ASK_SYSTEM_PROMPT}
    user = router.messages[1]["content"]
    assert "apa itu normalisasi?" in user
    assert "Normalisasi mengurangi redundansi" in user
    assert "[courses]" in user
    assert "drive:courses/basis-data.pdf" in user
    assert "Catatan ERD" in user and "[personal]" in user


def test_sources_appended_when_missing():
    reader = FakeReader(
        discovered=("courses",),
        data={"courses": [Fact("1", "x", "drive:a.pdf")]},
    )
    out = run("/ask apa?", reader, FakeRouter("Jawaban."))
    assert out.startswith("Jawaban.")
    quote = "<blockquote expandable><b>Sumber · 1 bank</b>\ncourses</blockquote>"
    assert out.endswith(quote)
    assert f"\n\n{quote}" in out


def test_sources_not_duplicated_when_present():
    reader = FakeReader(
        discovered=("personal", "courses", "drive-hindsight-bridge"),
        data={
            "personal": [Fact("1", "Nama Budi")],
            "courses": [Fact("2", "x", "drive:a.pdf")],
            "drive-hindsight-bridge": [Fact("3", "bridge")],
        },
    )
    messy = (
        "Jawaban.\n\nSumber: [personal]. [courses] [drive-hindsight-bridge]"
    )
    out = run("/ask apa?", reader, FakeRouter(messy))
    assert out.lower().count("sumber") == 1  # only the bot's quote title
    assert "[personal]" not in out
    assert "<blockquote expandable><b>Sumber · 3 bank</b>" in out
    assert "personal\ncourses\ndrive-hindsight-bridge</blockquote>" in out


def test_rank_dedup_and_cap():
    facts_a = [Fact(str(i), f"fakta unik {i}", score=1.0 - i * 0.01) for i in range(20)]
    facts_b = [Fact(str(i), f"fakta unik {i}", score=0.5) for i in range(20)]
    ranked = ask.rank_facts([("personal", facts_a), ("app-alpha", facts_b)])
    assert len(ranked) <= ask.MAX_FACTS
    texts_seen = [f.text for _, f in ranked]
    assert len(texts_seen) == len(set(texts_seen))


def test_merge_capped():
    facts = [Fact(str(i), f"f{i}") for i in range(30)]
    reader = FakeReader(
        discovered=("personal", "courses"),
        data={"personal": facts, "courses": facts},
    )
    router = FakeRouter()
    run("/ask apa?", reader, router)
    assert router.messages[1]["content"].count("\n") <= ask.MAX_FACTS + 2


# --- errors ---

def test_hindsight_error():
    reader = FakeReader(discovered=("personal", "courses"), error=HindsightError("down"))
    assert run("/ask apa?", reader, FakeRouter()) == texts.ASK_HINDSIGHT_DOWN


def test_ai_unavailable():
    reader = FakeReader(
        discovered=("personal",),
        data={"personal": [Fact("1", "x")]},
    )
    assert run("/ask apa?", reader, FakeRouter(error=AIUnavailable("x"))) == texts.ASK_AI_UNAVAILABLE


def test_discovery_failure_falls_back_to_personal():
    class BoomReader(FakeReader):
        async def discover_banks(self):
            raise HindsightError("list failed")

    reader = BoomReader(data={"personal": [Fact("1", "Nama saya Budi")]})
    router = FakeRouter()
    out = run("/ask siapa saya", reader, router)
    assert [b for b, _ in reader.calls] == ["personal"]
    assert out.startswith("Jawaban singkat.")


def test_split_telegram_text_chunks_long_replies():
    text = ("kata " * 2000).strip()
    chunks = ask.split_telegram_text(text, limit=100)
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(chunks).replace(" ", "") == text.replace(" ", "")


def test_prompt_forbids_model_sumber_and_asks_for_mobile_layout():
    prompt = texts.ASK_SYSTEM_PROMPT.lower()
    assert "jangan tulis baris sumber" in prompt
    assert "baris pertama" in prompt
    assert "- " in texts.ASK_SYSTEM_PROMPT


class _AskMessage:
    def __init__(self, text, fail_html=False):
        self.text = text
        self.fail_html = fail_html
        self.calls = []

    async def reply_text(self, text, **kwargs):
        self.calls.append((text, kwargs))
        if self.fail_html and kwargs.get("parse_mode") == "HTML":
            from telegram.error import BadRequest

            raise BadRequest("Can't parse entities: unsupported start tag")
        return SimpleNamespace(message_id=len(self.calls))


def test_ask_command_sends_html_and_falls_back_on_bad_request():
    reader = FakeReader(
        discovered=("personal",),
        data={"personal": [Fact("1", "Nama saya Budi")]},
    )
    router = FakeRouter("Kamu **Budi**.")
    message = _AskMessage("/ask siapa saya", fail_html=True)
    update = SimpleNamespace(effective_message=message)
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"hindsight": reader, "router": router})
    )
    asyncio.run(ask.ask_command(update, context))
    assert len(message.calls) == 2
    html_text, html_kw = message.calls[0]
    assert html_kw.get("parse_mode") == "HTML"
    assert html_kw.get("disable_web_page_preview") is True
    assert "<b>Budi</b>" in html_text
    plain_text, plain_kw = message.calls[1]
    assert "parse_mode" not in plain_kw
    assert "**" not in plain_text
    assert "<b>" not in plain_text
    assert "Budi" in plain_text
