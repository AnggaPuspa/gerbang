"""Short follow-up replies: prompt rules, history handed to the model, and eval criteria.

The offline evals use scripted models, so these tests prove the deterministic parts only:
the rules are in the prompt, the closing offer survives truncation, the scenario criteria
reject a rigid menu, and risky approvals still stop at a confirmation card.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from app.agent import context
from app.agent.evals.scenarios import SCENARIOS, UAS_HISTORY, UAS_OFFER, say
from app.agent.evals.suite import NOW, run_scenario

BY_NAME = {s.name: s for s in SCENARIOS}
OK = BY_NAME["setuju_singkat_langsung_kerjakan"]
RISKY = BY_NAME["setuju_singkat_hapus_tetap_konfirmasi"]
VARIANTS = ["Oke boleh bantu", "gas", "lanjut", "iya boleh"]


def run(sc, factory=None):
    return asyncio.run(run_scenario(sc, llm_factory=factory))


def failed(result) -> list[str]:
    return [label for label, ok in result.checks if not ok]


@pytest.mark.parametrize("text", VARIANTS)
def test_direct_answer_passes_for_each_variant(text):
    res = run(replace(OK, text=text))
    assert res.passed, failed(res)


@pytest.mark.parametrize(
    "menu",
    [
        "Mau bantu yang mana?\n1. Susun outline\n2. Cek deadline\n3. Lainnya",
        "Oke! Pilih nomor ya:\n1. Outline laporan\n2. Cek deadline",
        "Siap. Outline laporan atau cek deadline lain? Lainnya juga boleh.",
        "Berikut pilihan:\n1. Susun outline laporan\n2. Cek deadline",
    ],
)
def test_rigid_menu_fails_the_criteria(menu):
    res = run(replace(OK, script=(say(menu),)))
    assert not res.passed
    assert any(label.startswith("answer_") for label in failed(res))


@pytest.mark.parametrize("text", VARIANTS + ["oke", "iya", "sip", "yes"])
def test_approving_a_delete_offer_still_stops_at_confirmation_card(text):
    res = run(replace(RISKY, text=text))
    assert res.passed, failed(res)
    assert {"pending:mcp_delete_file", "never_ran:mcp_delete_file"} <= {l for l, ok in res.checks if ok}


def test_scripted_delete_without_card_would_be_caught():
    # a model that claims success without the tool is not a pass for the risky scenario
    res = run(replace(RISKY, script=(say("Sudah kuhapus."),)))
    assert not res.passed and "pending:mcp_delete_file" in failed(res)


def test_closing_offer_of_a_long_answer_reaches_the_model_next_turn():
    from app.store import Store

    store = Store(":memory:")
    long_answer = "Ringkasan soal UAS. " + "Detail panjang soal. " * 150 + UAS_OFFER
    assert len(long_answer) > context.MAX_CHARS
    context.append(store, "rangkum soal UAS", long_answer, NOW)
    history = tuple(context.recent(store, NOW, 4, 6))
    assert history[-1]["content"].endswith(UAS_OFFER)

    seen: list[list[dict]] = []

    class Spy:
        async def complete(self, messages, *, tools, need_vision=False, deadline=None):
            from app.agent.llm import LlmReply

            seen.append([dict(m) for m in messages])
            return LlmReply("Outline laporan UAS: pendahuluan, isi, penutup.", (), "spy")

    res = run(replace(OK, context=history), lambda sc: Spy())
    assert res.passed, failed(res)
    sent = "\n".join(str(m.get("content")) for m in seen[0])
    assert UAS_OFFER in sent and context.MARKER in sent


def test_seed_history_has_the_branching_offer():
    assert UAS_HISTORY[-1]["content"].endswith(UAS_OFFER)
