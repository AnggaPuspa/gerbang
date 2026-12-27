"""build_facts and dispatch hand-off (task 10.4)."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from app import dispatch as d
from app.memory.history import AnswerState
from app.routing import MessageKind, ReplyTarget, Route
from app.store import LOCAL_TZ

NOW = datetime(2025, 1, 1, 9, 0, tzinfo=LOCAL_TZ)
FRESH = int(NOW.timestamp()) - 60  # 1 minute old
EXPIRED = int(NOW.timestamp()) - 3600  # past the 15 minute validity, still stored


class FakeStore:
    def __init__(self, quiz_id=None, answer=AnswerState.UNKNOWN, session=None, ui_prompts=None,
                 broken_settings=False):
        self.quiz_id, self.answer, self.session = quiz_id, answer, session
        self.ui_prompts = dict(ui_prompts or {})  # message id -> created epoch seconds
        self.broken_settings = broken_settings

    def get_active_quiz(self):
        return None if self.quiz_id is None else SimpleNamespace(quiz_message_id=self.quiz_id)

    def answer_message_state(self, mid, now, idle):
        return self.answer

    def get_ask_session(self, now, idle):
        return self.session

    def get_setting(self, key):
        if self.broken_settings:
            raise RuntimeError("db down")
        mid = int(key.removeprefix("uip:"))
        if mid not in self.ui_prompts:
            return None
        return json.dumps({"k": "ask", "r": "", "t": self.ui_prompts[mid]})


class FakeRepo:
    def __init__(self, ids=()):
        self.ids = set(ids)

    def get_prompt(self, mid):
        return object() if mid in self.ids else None


def msg(text="halo", reply_to=None, **kw):
    reply = None if reply_to is None else SimpleNamespace(message_id=reply_to)
    base = dict(text=text, reply_to_message=reply, chat_id=1, caption=None, voice=None,
                audio=None, photo=None, document=None, forward_origin=None, forward_date=None)
    base.update(kw)
    return SimpleNamespace(**base)


def data(store, repo=None, agent=None):
    bd = {"store": store, "settings": SimpleNamespace(followup_idle_minutes=15),
          "routine_repo": repo}
    if agent is not None:
        bd["agent"] = agent
    return bd


@pytest.mark.parametrize(
    "store,repo,reply,expected",
    [
        (FakeStore(quiz_id=7, answer=AnswerState.ACTIVE), FakeRepo([7]), 7, ReplyTarget.QUIZ),
        (FakeStore(answer=AnswerState.ACTIVE), FakeRepo([7]), 7, ReplyTarget.EDIT_PROMPT),
        (FakeStore(answer=AnswerState.ACTIVE, ui_prompts={7: FRESH}), FakeRepo(), 7,
         ReplyTarget.UI_PROMPT),
        (FakeStore(answer=AnswerState.ACTIVE, ui_prompts={7: EXPIRED}), FakeRepo(), 7,
         ReplyTarget.UI_PROMPT),
        (FakeStore(quiz_id=7, ui_prompts={7: FRESH}), FakeRepo(), 7, ReplyTarget.QUIZ),
        (FakeStore(ui_prompts={7: FRESH}), FakeRepo([7]), 7, ReplyTarget.EDIT_PROMPT),
        (FakeStore(answer=AnswerState.ACTIVE, ui_prompts={8: FRESH}), FakeRepo(), 7,
         ReplyTarget.ANSWER_ACTIVE),
        (FakeStore(answer=AnswerState.ACTIVE), FakeRepo(), 7, ReplyTarget.ANSWER_ACTIVE),
        (FakeStore(answer=AnswerState.ENDED), FakeRepo(), 7, ReplyTarget.ANSWER_ENDED),
        (FakeStore(), FakeRepo(), 7, ReplyTarget.OTHER),
        (FakeStore(), FakeRepo(), None, ReplyTarget.NONE),
    ],
)
def test_reply_target_lookup_order(store, repo, reply, expected):
    assert d.build_facts(msg(reply_to=reply), data(store, repo), NOW).reply_target is expected


def test_prompt_lookup_error_falls_back_to_other():
    store = FakeStore(answer=AnswerState.ACTIVE, broken_settings=True)
    facts = d.build_facts(msg(reply_to=7), data(store), NOW)
    assert facts.reply_target is ReplyTarget.OTHER


def test_facts_kind_and_flags():
    f = d.build_facts(msg("/x"), data(FakeStore(session=object())), NOW)
    assert f.starts_with_slash and f.session_active and f.kind is MessageKind.TEXT
    f = d.build_facts(msg("https://a.com"), data(FakeStore()), NOW)
    assert f.url_only and not f.session_active
    f = d.build_facts(msg(None, voice=object()), data(FakeStore()), NOW)
    assert f.kind is MessageKind.VOICE
    f = d.build_facts(msg(None, caption="c", document=SimpleNamespace(mime_type="application/pdf")),
                      data(FakeStore()), NOW)
    assert f.kind is MessageKind.DOCUMENT_SUBMIT  # non-image document + caption goes to the agent
    f = d.build_facts(msg(None, caption="c", video=object()), data(FakeStore()), NOW)
    assert f.kind is MessageKind.CAPTION_ONLY  # non-document media: unchanged
    assert d.build_facts(msg(None), data(FakeStore()), NOW).kind is MessageKind.OTHER


def run_dispatch(monkeypatch, message, store, repo=None, hook=None, agent=None):
    calls = []

    def rec(name):
        async def _f(*a, **k):
            calls.append(name)
        return _f

    monkeypatch.setattr(d.refresher, "quiz_reply_handler", rec("quiz"))
    monkeypatch.setattr(d.followup, "followup_handler", rec("followup"))
    monkeypatch.setattr(d.followup, "reopen_handler", rec("reopen"))
    monkeypatch.setattr(d.prompts, "ui_input_handler", rec("ui"))
    monkeypatch.setattr(d.capture_handlers, "capture_text", rec("text"))
    monkeypatch.setattr(d.capture_handlers, "capture_media", rec("media"))
    bd = data(store, repo, agent)
    if hook:
        bd[d.ROUTINE_INPUT_HOOK] = rec("routine")

    async def reply_text(t, **k):
        calls.append("unsupported")

    message.reply_text = reply_text
    ctx = SimpleNamespace(application=SimpleNamespace(bot_data=bd))
    asyncio.run(d.dispatch(SimpleNamespace(effective_message=message), ctx))
    return calls


def test_dispatch_routes(monkeypatch):
    s = FakeStore
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(quiz_id=7)) == ["quiz"]
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(), FakeRepo([7]), hook=True) == ["routine"]
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(answer=AnswerState.ACTIVE)) == ["followup"]
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(answer=AnswerState.ENDED)) == ["reopen"]
    assert run_dispatch(monkeypatch, msg(), s(session=object())) == ["followup"]
    assert run_dispatch(monkeypatch, msg(), s()) == ["text"]
    assert run_dispatch(monkeypatch, msg(None, voice=object()), s()) == ["media"]
    assert run_dispatch(monkeypatch, msg(None), s()) == ["unsupported"]
    assert run_dispatch(monkeypatch, msg("/ask x"), s()) == []


def test_dispatch_hands_ui_prompt_replies_to_ui_input_handler(monkeypatch):
    s = FakeStore
    fresh, expired = {7: FRESH}, {7: EXPIRED}
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(ui_prompts=fresh)) == ["ui"]
    # An expired prompt still goes to the handler so it can show the expired notice.
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(ui_prompts=expired)) == ["ui"]
    # It wins over an active answer session and over a plain-text session.
    both = s(answer=AnswerState.ACTIVE, session=object(), ui_prompts=fresh)
    assert run_dispatch(monkeypatch, msg(reply_to=7), both) == ["ui"]
    # A slash command and a non-text reply are not UI input.
    assert run_dispatch(monkeypatch, msg("/ask x", reply_to=7), s(ui_prompts=fresh)) == []
    assert run_dispatch(monkeypatch, msg(None, reply_to=7, voice=object()), s(ui_prompts=fresh)) == ["media"]
    # A reply to a different message is a normal capture.
    assert run_dispatch(monkeypatch, msg(reply_to=8), s(ui_prompts=fresh)) == ["text"]
    # The quiz and routine prompt lookups keep priority.
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(quiz_id=7, ui_prompts=fresh)) == ["quiz"]
    assert run_dispatch(monkeypatch, msg(reply_to=7), s(ui_prompts=fresh), FakeRepo([7]), hook=True) == ["routine"]


def test_routine_input_without_handler_is_ignored(monkeypatch):
    assert run_dispatch(monkeypatch, msg(reply_to=7), FakeStore(), FakeRepo([7])) == []


def _stub_agent_handlers(monkeypatch, calls):
    import sys
    import types

    mod = types.ModuleType("app.agent.handlers")

    async def agent_message(*a, **k):
        calls.append("agent_text")

    async def agent_photo(*a, **k):
        calls.append("agent_photo")

    mod.agent_message, mod.agent_photo = agent_message, agent_photo
    monkeypatch.setitem(sys.modules, "app.agent.handlers", mod)


def _run_agent(monkeypatch, message, store, repo=None, **kw):
    calls = []
    _stub_agent_handlers(monkeypatch, calls)
    # run_dispatch records its own calls; merge both lists.
    return run_dispatch(monkeypatch, message, store, repo, agent=object(), **kw) + calls


def test_build_facts_agent_enabled_flag():
    assert d.build_facts(msg(), data(FakeStore(), agent=object()), NOW).agent_enabled is True
    assert d.build_facts(msg(), data(FakeStore()), NOW).agent_enabled is False


def test_dispatch_agent_on_routes_text_and_images(monkeypatch):
    s = FakeStore
    assert _run_agent(monkeypatch, msg(), s()) == ["agent_text"]
    # Agent wins over a plain-text follow-up session.
    assert _run_agent(monkeypatch, msg(), s(session=object())) == ["agent_text"]
    assert _run_agent(monkeypatch, msg(None, photo=[object()]), s()) == ["agent_photo"]
    doc = SimpleNamespace(mime_type="image/png")
    assert _run_agent(monkeypatch, msg(None, document=doc), s()) == ["agent_photo"]


def test_dispatch_agent_on_keeps_other_routes(monkeypatch):
    s = FakeStore
    assert _run_agent(monkeypatch, msg("https://a.com"), s()) == ["text"]
    assert _run_agent(monkeypatch, msg(forward_origin=object()), s()) == ["text"]
    assert _run_agent(monkeypatch, msg(reply_to=8), s()) == ["text"]
    assert _run_agent(monkeypatch, msg(None, voice=object()), s()) == ["media"]
    assert _run_agent(monkeypatch, msg(None, photo=[object()], reply_to=8), s()) == ["media"]
    assert _run_agent(monkeypatch, msg("/ask x"), s()) == []
    assert _run_agent(monkeypatch, msg(reply_to=7), s(quiz_id=7)) == ["quiz"]
    assert _run_agent(monkeypatch, msg(reply_to=7), s(), FakeRepo([7]), hook=True) == ["routine"]
    assert _run_agent(monkeypatch, msg(reply_to=7), s(ui_prompts={7: FRESH})) == ["ui"]
    assert _run_agent(monkeypatch, msg(reply_to=7), s(answer=AnswerState.ACTIVE)) == ["followup"]
    assert _run_agent(monkeypatch, msg(reply_to=7), s(answer=AnswerState.ENDED)) == ["reopen"]


def test_dispatch_agent_off_is_unchanged(monkeypatch):
    calls = []
    _stub_agent_handlers(monkeypatch, calls)
    s = FakeStore
    assert run_dispatch(monkeypatch, msg(), s()) == ["text"]
    assert run_dispatch(monkeypatch, msg(), s(session=object())) == ["followup"]
    assert run_dispatch(monkeypatch, msg(None, photo=[object()]), s()) == ["media"]
    assert calls == []


def test_dispatch_agent_import_failure_falls_back_to_capture(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "app.agent.handlers", None)  # import raises ImportError
    s = FakeStore
    assert run_dispatch(monkeypatch, msg(), s(), agent=object()) == ["text"]
    assert run_dispatch(monkeypatch, msg(None, photo=[object()]), s(), agent=object()) == ["media"]

def _stub_agent_with_voice(monkeypatch, calls):
    _stub_agent_handlers(monkeypatch, calls)
    import sys

    mod = sys.modules["app.agent.handlers"]

    async def agent_voice(*a, **k):
        calls.append("agent_voice")

    async def agent_document(*a, **k):
        calls.append("agent_document")

    mod.agent_voice, mod.agent_document = agent_voice, agent_document


def _dispatch_with(monkeypatch, message, *, agent=True):
    calls = []
    _stub_agent_with_voice(monkeypatch, calls)
    store = FakeStore()
    seen = run_dispatch(monkeypatch, message, store, agent=object() if agent else None)
    return seen + calls


def _run_with_media(monkeypatch, message, *, flag, worker=True, agent=True):
    calls = []
    _stub_agent_with_voice(monkeypatch, calls)
    original = d.build_facts

    def build(m, bd, now):
        bd["settings"].media = SimpleNamespace(voice_to_agent=flag)
        if worker:
            bd["media"] = object()
        return original(m, bd, now)

    monkeypatch.setattr(d, "build_facts", build)
    return run_dispatch(monkeypatch, message, FakeStore(), agent=object() if agent else None) + calls


def test_dispatch_voice_default_goes_to_capture(monkeypatch):
    assert _run_with_media(monkeypatch, msg(None, voice=object()), flag=False) == ["media"]
    assert _run_with_media(monkeypatch, msg(None, audio=object()), flag=False) == ["media"]


def test_dispatch_voice_with_flag_goes_to_agent_voice_only(monkeypatch):
    assert _run_with_media(monkeypatch, msg(None, voice=object()), flag=True) == ["agent_voice"]
    assert _run_with_media(monkeypatch, msg(None, audio=object()), flag=True) == ["agent_voice"]


def test_dispatch_voice_flag_without_worker_or_agent_stays_capture(monkeypatch):
    assert _run_with_media(monkeypatch, msg(None, voice=object()), flag=True, worker=False) == ["media"]
    assert _run_with_media(monkeypatch, msg(None, voice=object()), flag=True, agent=False) == ["media"]


def test_dispatch_forwarded_or_reply_voice_with_flag_goes_to_capture(monkeypatch):
    assert _run_with_media(monkeypatch, msg(None, voice=object(), forward_origin=object()), flag=True) == ["media"]
    assert _run_with_media(monkeypatch, msg(None, voice=object(), reply_to=8), flag=True) == ["media"]


def test_dispatch_photo_image_document_and_album(monkeypatch):
    assert _dispatch_with(monkeypatch, msg(None, photo=[object()])) == ["agent_photo"]
    png = SimpleNamespace(mime_type="image/png")
    assert _dispatch_with(monkeypatch, msg(None, document=png)) == ["agent_photo"]
    album = [msg(None, photo=[object()], media_group_id="g1") for _ in range(3)]
    assert [_dispatch_with(monkeypatch, m) for m in album] == [["agent_photo"]] * 3


def test_dispatch_pdf_document_file_and_submit(monkeypatch):
    pdf = SimpleNamespace(mime_type="application/pdf")
    assert _dispatch_with(monkeypatch, msg(None, document=pdf)) == ["agent_document"]
    assert _dispatch_with(
        monkeypatch, msg(None, document=pdf, caption="simpan ke folder arsip")
    ) == ["agent_document"]


def test_dispatch_lms_submit_caption_flow_unchanged(monkeypatch):
    pdf = SimpleNamespace(mime_type="application/pdf")
    submit = msg(None, document=pdf, caption="kumpulkan tugas ini")
    assert d.build_facts(submit, data(FakeStore()), NOW).kind is MessageKind.DOCUMENT_SUBMIT
    assert _dispatch_with(monkeypatch, submit) == ["agent_document"]  # agent on
    assert _dispatch_with(monkeypatch, submit, agent=False) == ["media"]  # agent off: capture


_FREE_CAPTIONS = ["tolong rangkum ini", "aplaod", "catatan rapat"]
_DOC_MIMES = ["text/markdown", "application/pdf", "text/plain", "text/csv",
              "application/vnd.openxmlformats-officedocument.wordprocessingml.document"]


def test_document_free_caption_goes_to_agent_not_unsupported(monkeypatch):
    for mime in _DOC_MIMES:
        for caption in _FREE_CAPTIONS:
            m = msg(None, document=SimpleNamespace(mime_type=mime, file_name="a.md"), caption=caption)
            assert d._kind(m) is MessageKind.DOCUMENT_SUBMIT
            assert _dispatch_with(monkeypatch, m) == ["agent_document"]


def test_document_blank_or_no_caption_is_document_file():
    pdf = SimpleNamespace(mime_type="application/pdf")
    assert d._kind(msg(None, document=pdf, caption="  \n ")) is MessageKind.DOCUMENT_FILE
    assert d._kind(msg(None, document=pdf)) is MessageKind.DOCUMENT_FILE


def test_image_document_free_caption_stays_image_document():
    png = SimpleNamespace(mime_type="image/png")
    assert d._kind(msg(None, document=png, caption="tolong rangkum ini")) is MessageKind.IMAGE_DOCUMENT


def test_document_free_caption_agent_off_reply_or_forward_saves_caption_as_note(monkeypatch):
    md = SimpleNamespace(mime_type="text/markdown")
    m = lambda **k: msg(None, document=md, caption="catatan rapat", **k)  # noqa: E731
    assert _dispatch_with(monkeypatch, m(), agent=False) == ["text"]
    assert _dispatch_with(monkeypatch, m(forward_origin=object())) == ["text"]
    assert _dispatch_with(monkeypatch, m(reply_to=8)) == ["text"]
    # a submit caption keeps the old agent-off path (unsupported reply for non-image files)
    sub = msg(None, document=md, caption="kumpul tugas")
    assert _dispatch_with(monkeypatch, sub, agent=False) == ["media"]
