"""Memory continuity through the real handlers: (a) two saved files then LMS submit, (b) card, Batal,
revision, (c) failed turn after a write then "coba ulang", (d) attachment list after a restart,
(e) prefix stability (tests/test_cache_stable_prefix.py), (f) recall after more than 8 turns and /baru."""
from __future__ import annotations

from app.agent import context as chat_context
from app.agent import copy
from app.agent.handlers import new_chat_command
from app.agent.runner import AgentRunner
from app.agent.tools import Risk, Tool
from tests.conftest import FakeMessage
from tests.test_agent_handlers_examples import Env, with_env
from tests.test_session_attachments import Time, make, put
from tests.test_session_trace import SCHEMA, Script, answer, call, say, tap

P1, P2 = "courses/entrepreneur/laporan-a.pdf", "courses/entrepreneur/slide-b.pptx"
SUMMARY = "[Ringkasan sesi]"


def install(env: Env, llm, upload_text: str):
    async def upload(ctx, args):
        return upload_text

    async def delete(ctx, args):
        return "ok"

    env.registry.register(
        Tool(name="drive_upload", description="u", schema=SCHEMA, risk=Risk.WRITE,
             handler=upload, status="s", group="drive")
    )
    env.registry.register(
        Tool(name="mcp_delete_path", description="d", schema={"type": "object", "properties": {"path": {"type": "string"}}},
             risk=Risk.DESTRUCTIVE, handler=delete, status="s", group="drive",
             confirm_summary=lambda ctx, a: f"Hapus {a.get('path')}")
    )
    env.agent.runner = AgentRunner(llm, env.registry, env.agent.config)


def seen_text(llm) -> str:
    return "\n".join(str(m.get("content") or "") for m in llm.seen[-1])


@with_env
async def test_a_two_saved_files_are_known_for_the_lms_submit_next_turn(env: Env):
    llm = Script(call("drive_upload", q="x"), answer("Sudah masuk Drive."), answer("Siap."))
    install(env, llm, f"Tersimpan di Drive: {P1}\nTersimpan di Drive: {P2}")
    await say(env, "simpan dua file ini")
    await say(env, "sekarang kumpulkan ke LMS")
    text = seen_text(llm)
    assert P1 in text and P2 in text


@with_env
async def test_b_card_batal_revision_keeps_the_request_and_cancellation(env: Env):
    llm = Script(call("mcp_delete_path", path="notes/lama.md"), answer("ok"))
    install(env, llm, "x")
    msg = await say(env, "hapus notes/lama.md")
    token = msg.replies[0].reply_markup.inline_keyboard[0][1].callback_data.split(":")[-1]
    await tap(env, f"ag:n:{token}", msg)
    await say(env, "jangan itu, hapus notes/baru.md saja")
    text = seen_text(llm)
    assert "hapus notes/lama.md" in text and copy.CONFIRM_CANCEL_CONTEXT_USER in text
    assert "mcp_delete_path dibatalkan path=notes/lama.md" in text


@with_env
async def test_c_failed_turn_after_a_write_lets_coba_ulang_know_what_happened(env: Env):
    llm = Script(call("drive_upload", q="x"), RuntimeError("boom"), answer("Lanjut."))
    install(env, llm, f"Tersimpan di Drive: {P1}")
    await say(env, "simpan laporan lalu kumpulkan")
    await say(env, "coba ulang")
    text = seen_text(llm)
    assert f"drive_upload berhasil path={P1}" in text and "diputus" in text
    assert "boom" not in text


def test_d_attachment_list_is_the_same_after_a_restart(tmp_path):
    t = Time()
    store, r = make(tmp_path / "bot.db", t)
    put(r, "a", "tugas.pdf")
    put(r, "b", "slide.pdf")
    store.close()
    store2, r2 = make(tmp_path / "bot.db", t)
    assert [(i.index, i.name) for i in r2.items(1)] == [(1, "tugas.pdf"), (2, "slide.pdf")]
    store2.close()


@with_env
async def test_f_early_path_is_recalled_after_8_turns_and_clean_after_new_chat(env: Env):
    replies = [call("drive_upload", q="x"), answer("Sudah.")] + [answer(f"jawab {i}") for i in range(2, 12)]
    llm = Script(*replies)
    install(env, llm, f"Tersimpan di Drive: {P1}")
    await say(env, "mulai sekarang jawab singkat\nsimpan laporan")
    for i in range(2, 11):
        await say(env, f"pertanyaan {i}")
    text = seen_text(llm)
    assert SUMMARY in text and P1 in text and "jawab singkat" in text
    assert llm.seen[-1][0]["role"] == "system" and SUMMARY not in llm.seen[-1][0]["content"]
    assert env.store.session_summary_get() is not None

    await new_chat_command(env.update(FakeMessage("/baru")), env.context)
    assert env.store.session_summary_get() is None and chat_context.recent(env.store, env.clock.now(), 8, 12) == []
    await say(env, "halo lagi")
    fresh = seen_text(llm)
    assert P1 not in fresh and SUMMARY not in fresh


def test_continuity_eval_scenarios_pass_offline():
    from app.agent.evals.scenarios import SCENARIOS
    from app.agent.evals.suite import PHASE7, run_suite_sync

    mine = tuple(s for s in SCENARIOS if s.name.startswith("memori_"))
    assert len(mine) == 5
    report = run_suite_sync(PHASE7, mine)
    assert report.passed == report.total == 5
