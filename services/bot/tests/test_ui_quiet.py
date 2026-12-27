"""Property test for Quiet_Mode in the capture path (spec task 9.4).

# Feature: telegram-ui-overhaul, Property 12: Quiet_Mode

**Validates: Requirements 12.2, 12.3**

Random capture kinds and outcomes run through the real handlers with fakes. With
Quiet_Mode on, a saved or already-saved outcome sends nothing and sets one final
saved reaction; a failure still replies (retry button and record where retryable).
With Quiet_Mode off the normal reply with its keyboard is sent.
"""
from __future__ import annotations

import asyncio

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.ai.openrouter import AIUnavailable
from app.capture.handlers import capture_text, start_capture
from app.capture.service import MediaRef
from app.ui import capture_ui
from tests.conftest import FakeRouter, FakeTranscriber, FakeVision
from tests.test_capture_flows import (
    CHAT,
    LONG_PAGE,
    WHEN,
    FakeLinks,
    drain,
    html_result,
    photo_ref,
    voice_ref,
)
from tests.test_ui_quiet_examples import quiet_env, text_update

SAVED, WORKING = capture_ui.REACT_SAVED, capture_ui.REACT_WORKING
KINDS = ["text", "forward", "voice", "photo", "link"]
FAILURES = ["unavailable", "timeout", "write", "reject"]
BODY = st.text(alphabet="abcdefghij ", min_size=3, max_size=40).filter(lambda s: s.strip())


def make_env(kind, failure, body, quiet):
    """Build the quiet_env context for one example; ``failure`` None means success."""
    kw: dict = {"router": FakeRouter(["Ringkasan singkat."] * 4)}
    transcriber = FakeTranscriber(body)
    vision = FakeVision("Sebuah kucing di sofa.", "MENU")
    if failure == "unavailable" or failure == "timeout":
        err = AIUnavailable("down") if failure == "unavailable" else TimeoutError("slow")
        transcriber, vision = FakeTranscriber(error=err), FakeVision(error=err)
    elif failure == "reject":
        transcriber, vision = FakeTranscriber(configured=False), FakeVision(configured=False)
    elif failure == "write":
        kw["notes_as_file"] = True
    kw.update(transcriber=transcriber, vision=vision)
    if kind == "link":
        kw["links"] = FakeLinks(html_result(LONG_PAGE))
    return quiet_env(on=quiet, **kw)


async def capture_once(e, kind, mid, body):
    """Run one capture of ``kind`` through the real handlers; return the user message."""
    if kind in ("voice", "photo"):
        voice = kind == "voice"
        await start_capture(
            e.app, chat_id=CHAT, message_id=mid, when=WHEN,
            progress_text="progress", reply_to_message_id=mid,
            job=(lambda: e.service.capture_voice(mid, voice_ref(), WHEN)) if voice
            else (lambda: e.service.capture_photo(mid, photo_ref(), WHEN)),
            retry=("voice", "voice1", None) if voice else ("photo", "photo1", None),
        )
        await drain(e.queue)
        return None
    text = f"{body} https://example.com/a" if kind == "link" else body
    update, context, msg = text_update(e, text, mid)
    await capture_text(update, context, text, is_forward=kind == "forward")
    await drain(e.queue)
    return msg


def final_markup(calls):
    marks = [kw.get("reply_markup") for n, kw in calls if n in ("send_message", "edit_message_text")]
    return marks[-1] if marks else None


def emojis(bot, start):
    return [r for _, _, r in bot.reactions[start:]]


def first_row(markup):
    return [b.callback_data for b in markup.inline_keyboard[0]]


@settings(max_examples=120, deadline=None, suppress_health_check=list(HealthCheck))
@given(
    kind=st.sampled_from(KINDS),
    repeat=st.booleans(),
    mid=st.integers(min_value=1, max_value=10_000),
    body=BODY,
)
def test_quiet_saved_and_already_saved_only_react(kind, repeat, mid, body):
    # Feature: telegram-ui-overhaul, Property 12: Quiet_Mode
    # **Validates: Requirements 12.2, 12.3**
    with make_env(kind, None, body, quiet=True) as e:
        runs = 2 if repeat else 1  # the second run is the already-saved outcome
        for run in range(runs):
            calls0, react0 = len(e.bot.calls), len(e.bot.reactions)
            msg = asyncio.run(capture_once(e, kind, mid, body))
            names = e.bot.names()[calls0:]
            assert set(names) == {"set_message_reaction"}, names
            assert e.bot.sent == [] and (msg is None or msg.replies == [])
            seq = emojis(e.bot, react0)
            assert seq.count([SAVED]) == 1 and seq[-1] == [SAVED]
            assert all(r == [WORKING] for r in seq[:-1]) and len(seq) <= 2
            # the working reaction may only appear first, and only for queued jobs
            if kind in ("text", "forward") or (kind == "link" and run == 1):
                assert seq == [[SAVED]]
        assert e.store.get_capture(mid) is not None
        assert e.repo.get_capture_retry(mid) is None


@settings(max_examples=120, deadline=None, suppress_health_check=list(HealthCheck))
@given(
    kind=st.sampled_from(KINDS),
    failure=st.sampled_from(FAILURES),
    mid=st.integers(min_value=1, max_value=10_000),
    body=BODY,
)
def test_quiet_failure_still_replies_with_retry_where_it_applied(kind, failure, mid, body):
    # Feature: telegram-ui-overhaul, Property 12: Quiet_Mode
    # **Validates: Requirements 12.2, 12.3**
    if kind not in ("voice", "photo"):
        failure = "write"  # provider and precheck failures only apply to media
    retryable = failure in ("unavailable", "timeout")
    with make_env(kind, failure, body, quiet=True) as e:
        msg = asyncio.run(capture_once(e, kind, mid, body))
        names = e.bot.names()
        assert names.count("send_message") == 1, names  # one reply, no progress message
        assert "edit_message_text" not in names and "delete_message" not in names
        assert msg is None or msg.replies == []
        (reply,) = e.bot.sent
        assert reply.text
        seq = emojis(e.bot, 0)
        assert [SAVED] not in seq
        if kind in ("voice", "photo", "link"):  # working reaction set, then cleared
            assert seq == [[WORKING], []]
        else:
            assert seq == []
        assert e.store.get_capture(mid) is None
        if retryable:
            assert first_row(reply.reply_markup)[0] == f"cr:{mid}"
            assert e.repo.get_capture_retry(mid) is not None
        else:
            assert reply.reply_markup is None
            assert e.repo.get_capture_retry(mid) is None


@settings(max_examples=100, deadline=None, suppress_health_check=list(HealthCheck))
@given(
    kind=st.sampled_from(KINDS),
    failure=st.one_of(st.none(), st.sampled_from(FAILURES)),
    mid=st.integers(min_value=1, max_value=10_000),
    body=BODY,
)
def test_quiet_off_keeps_normal_replies(kind, failure, mid, body):
    # Feature: telegram-ui-overhaul, Property 12: Quiet_Mode
    # **Validates: Requirements 12.2, 12.3**
    if failure is not None and kind not in ("voice", "photo"):
        failure = "write"
    with make_env(kind, failure, body, quiet=False) as e:
        asyncio.run(capture_once(e, kind, mid, body))
        markup = final_markup(e.bot.calls)
        assert WORKING not in [r for rs in emojis(e.bot, 0) for r in rs]
        if failure is None:
            assert e.bot.sent  # a reply (the progress message for queued jobs)
            assert markup is not None and first_row(markup) == [f"un:{mid}", "ls:", f"del:{mid}"]
            assert emojis(e.bot, 0) == [[SAVED]]
        else:
            assert e.bot.sent and [SAVED] not in emojis(e.bot, 0)
            if failure in ("unavailable", "timeout"):
                assert first_row(markup)[0] == f"cr:{mid}"
                assert e.repo.get_capture_retry(mid) is not None
            else:
                assert markup is None
