"""Property tests for app/routing.py (pure routing)."""
from __future__ import annotations

import itertools

from hypothesis import given, strategies as st

from app.routing import (
    MessageFacts,
    MessageKind,
    ReplyTarget,
    Route,
    decide_route,
)

K, T = MessageKind, ReplyTarget

# Independent reference: the ordered rule table of Requirement 20.1, written as
# (name, predicate, route) rows and evaluated first match wins.
_CAPTURE_KINDS = (
    K.TEXT, K.CAPTION_ONLY, K.VOICE, K.AUDIO, K.PHOTO, K.IMAGE_DOCUMENT, K.DOCUMENT_SUBMIT
)

_RULES = (
    ("command", lambda f: f.kind == K.TEXT and f.starts_with_slash, Route.COMMAND),
    ("quiz", lambda f: f.kind == K.TEXT and f.reply_target == T.QUIZ, Route.QUIZ_ANSWER),
    (
        "prompt",
        lambda f: f.kind == K.TEXT and f.reply_target == T.EDIT_PROMPT,
        Route.ROUTINE_INPUT,
    ),
    (
        "ui_prompt",
        lambda f: f.kind == K.TEXT and f.reply_target == T.UI_PROMPT,
        Route.UI_INPUT,
    ),
    (
        "answer_active",
        lambda f: f.kind == K.TEXT and f.reply_target == T.ANSWER_ACTIVE,
        Route.FOLLOWUP,
    ),
    (
        "answer_ended",
        lambda f: f.kind == K.TEXT and f.reply_target == T.ANSWER_ENDED,
        Route.REOPEN,
    ),
    (
        "plain_in_session",
        lambda f: f.kind == K.TEXT
        and f.reply_target == T.NONE
        and f.session_active
        and not f.is_forward
        and not f.url_only,
        Route.FOLLOWUP,
    ),
    ("capture", lambda f: f.kind in _CAPTURE_KINDS, Route.CAPTURE),
)


# The Agent rules of personal-agent design.md "Routing", inserted at fixed positions.
_AGENT_TEXT = (
    "agent_text",
    lambda f: f.kind == K.TEXT
    and f.agent_enabled
    and f.reply_target == T.NONE
    and not f.is_forward
    and not f.url_only,
    Route.AGENT,
)
_AGENT_MEDIA = (
    "agent_media",
    lambda f: f.kind in (K.PHOTO, K.IMAGE_DOCUMENT)
    and f.agent_enabled
    and f.reply_target == T.NONE,
    Route.AGENT,
)
_AGENT_DOC = (
    "agent_doc",
    lambda f: f.kind in (K.DOCUMENT_SUBMIT, K.DOCUMENT_FILE)
    and f.agent_enabled
    and f.reply_target == T.NONE
    and not f.is_forward,
    Route.AGENT,
)
_AGENT_RULES = (
    _RULES[:6] + (_AGENT_TEXT,) + _RULES[6:7] + (_AGENT_MEDIA, _AGENT_DOC) + _RULES[7:]
)


def legacy_route(f: MessageFacts) -> Route:
    """The pre-Agent rule table (agent_enabled ignored)."""
    for _name, predicate, route in _RULES:
        if predicate(f):
            return route
    return Route.UNSUPPORTED


def reference_route(f: MessageFacts) -> Route:
    for _name, predicate, route in _AGENT_RULES:
        if predicate(f):
            return route
    return Route.UNSUPPORTED


def _all_facts():
    for kind, slash, fwd, url, target, active, agent in itertools.product(
        MessageKind,
        (False, True),
        (False, True),
        (False, True),
        ReplyTarget,
        (False, True),
        (False, True),
    ):
        yield MessageFacts(kind, slash, fwd, url, target, active, agent)


# Feature: daily-capture-routines-natural-ask, Property 1: Routing is total, deterministic and matches the rule table
# **Validates: Requirements 20.1, 20.6, 20.7**
# Feature: telegram-ui-overhaul, Property 3: Routing stays total and deterministic with UI prompts
# **Validates: Requirements 2.5, 14.5**
def test_routing_exhaustive_product_matches_reference():
    count = 0
    for facts in _all_facts():
        first = decide_route(facts)
        assert isinstance(first, Route)
        assert decide_route(facts) is first
        assert first is reference_route(facts), facts
        count += 1
    assert count == len(MessageKind) * 2 * 2 * 2 * len(ReplyTarget) * 2 * 2


facts_strategy = st.builds(
    MessageFacts,
    kind=st.sampled_from(list(MessageKind)),
    starts_with_slash=st.booleans(),
    is_forward=st.booleans(),
    url_only=st.booleans(),
    reply_target=st.sampled_from(list(ReplyTarget)),
    session_active=st.booleans(),
    agent_enabled=st.booleans(),
)
legacy_facts_strategy = facts_strategy.map(lambda f: __import__("dataclasses").replace(f, agent_enabled=False))


# Feature: daily-capture-routines-natural-ask, Property 1: Routing is total, deterministic and matches the rule table
# **Validates: Requirements 20.1, 20.6, 20.7**
# Feature: telegram-ui-overhaul, Property 3: Routing stays total and deterministic with UI prompts
# **Validates: Requirements 2.5, 14.5**
@given(facts_strategy)
def test_routing_is_total_deterministic_and_matches_reference(facts):
    result = decide_route(facts)
    assert isinstance(result, Route)
    assert decide_route(facts) is result
    assert result is reference_route(facts)


def _is_plain_text(f: MessageFacts) -> bool:
    return (
        f.kind == K.TEXT
        and f.reply_target == T.NONE
        and not f.starts_with_slash
        and not f.is_forward
        and not f.url_only
    )


# Feature: daily-capture-routines-natural-ask, Property 2: Plain messages follow the session state, everything else does not
# **Validates: Requirements 20.2, 20.3, 22.3, 25.6**
@given(legacy_facts_strategy)
def test_session_state_only_affects_plain_text(facts):
    from dataclasses import replace

    on = decide_route(replace(facts, session_active=True))
    off = decide_route(replace(facts, session_active=False))
    if _is_plain_text(facts):
        assert on is Route.FOLLOWUP
        assert off is Route.CAPTURE
    else:
        assert on is off
        if facts.kind in (K.VOICE, K.AUDIO, K.PHOTO, K.IMAGE_DOCUMENT):
            assert on is Route.CAPTURE
    if facts.reply_target == T.NONE and not facts.session_active:
        assert off not in (Route.FOLLOWUP, Route.REOPEN)


# Feature: daily-capture-routines-natural-ask, Property 3: Command and reply precedence, captions are never questions
# **Validates: Requirements 20.4, 20.5, 23.1, 23.7, 27.1, 27.2, 16.5**
@given(legacy_facts_strategy)
def test_command_and_reply_precedence(facts):
    result = decide_route(facts)
    # A leading slash on text is always a command, whatever else is true.
    if facts.kind == K.TEXT and facts.starts_with_slash:
        assert result is Route.COMMAND
    else:
        assert result is not Route.COMMAND
    # Captions and media never become questions or reply-driven routes.
    if facts.kind != K.TEXT:
        assert result in (Route.CAPTURE, Route.UNSUPPORTED)
    if facts.kind == K.TEXT and not facts.starts_with_slash:
        # Reply precedence: quiz, edit prompt, UI prompt, answer (active/ended), in that order.
        expected = {
            T.QUIZ: Route.QUIZ_ANSWER,
            T.EDIT_PROMPT: Route.ROUTINE_INPUT,
            T.UI_PROMPT: Route.UI_INPUT,
            T.ANSWER_ACTIVE: Route.FOLLOWUP,
            T.ANSWER_ENDED: Route.REOPEN,
        }
        if facts.reply_target in expected:
            assert result is expected[facts.reply_target]
        elif facts.reply_target == T.OTHER:
            # Reply to an unrelated message is a capture, even inside a session.
            assert result is Route.CAPTURE


# Feature: personal-agent, Property 1: Routing stays total and deterministic with the Agent
# **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.7**
def test_agent_disabled_routes_equal_pre_agent_routes():
    from dataclasses import replace
    for facts in _all_facts():
        off = replace(facts, agent_enabled=False)
        assert decide_route(off) is legacy_route(off), off
        assert decide_route(off) is not Route.AGENT


# Feature: personal-agent, Property 1: Routing stays total and deterministic with the Agent
# **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.7**
@given(facts_strategy)
def test_agent_route_only_for_unreplied_plain_text_and_images(facts):
    result = decide_route(facts)
    if result is Route.AGENT:
        assert facts.agent_enabled and facts.reply_target == T.NONE
        assert facts.kind in (
            K.TEXT, K.PHOTO, K.IMAGE_DOCUMENT, K.DOCUMENT_SUBMIT, K.DOCUMENT_FILE
        )
        if facts.kind in (K.DOCUMENT_SUBMIT, K.DOCUMENT_FILE):
            assert not facts.is_forward
        if facts.kind == K.TEXT:
            assert not facts.starts_with_slash and not facts.is_forward and not facts.url_only
    elif facts.agent_enabled:
        assert result is legacy_route(facts)

def test_drive_caption_regex_does_not_hijack_plain_notes():
    from app.dispatch import _DRIVE_CAPTION_RE

    assert not _DRIVE_CAPTION_RE.search("catatan dosen ada di drive")
    assert _DRIVE_CAPTION_RE.search("simpan ke drive")
    assert _DRIVE_CAPTION_RE.search("taruh di drive")


def _facts(kind, **kw):
    base = dict(kind=kind, starts_with_slash=False, is_forward=False, url_only=False,
                reply_target=T.NONE, session_active=False, agent_enabled=True)
    base.update(kw)
    return MessageFacts(**base)


def test_voice_and_audio_default_stay_on_capture():
    for kind in (K.VOICE, K.AUDIO):
        assert decide_route(_facts(kind)) is Route.CAPTURE
        assert decide_route(_facts(kind, agent_enabled=False, voice_to_agent=True)) is Route.CAPTURE


def test_voice_with_flag_routes_to_agent():
    for kind in (K.VOICE, K.AUDIO):
        assert decide_route(_facts(kind, voice_to_agent=True)) is Route.AGENT


def test_voice_with_flag_keeps_capture_for_forward_and_replies():
    for kind in (K.VOICE, K.AUDIO):
        assert decide_route(_facts(kind, voice_to_agent=True, is_forward=True)) is Route.CAPTURE
        for target in (T.QUIZ, T.UI_PROMPT, T.ANSWER_ACTIVE, T.OTHER):
            assert decide_route(_facts(kind, voice_to_agent=True, reply_target=target)) is Route.CAPTURE


def test_photo_image_document_and_pdf_routes_with_agent():
    assert decide_route(_facts(K.PHOTO)) is Route.AGENT
    assert decide_route(_facts(K.IMAGE_DOCUMENT)) is Route.AGENT
    assert decide_route(_facts(K.DOCUMENT_FILE)) is Route.AGENT
    assert decide_route(_facts(K.DOCUMENT_SUBMIT)) is Route.AGENT
    assert decide_route(_facts(K.PHOTO, agent_enabled=False)) is Route.CAPTURE
    assert decide_route(_facts(K.DOCUMENT_SUBMIT, agent_enabled=False)) is Route.CAPTURE
    assert decide_route(_facts(K.DOCUMENT_FILE, agent_enabled=False)) is Route.UNSUPPORTED
