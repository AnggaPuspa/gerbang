"""Unit tests for the OpenRouter router and /model output (Req 6.4-6.13)."""
from __future__ import annotations

import asyncio
import logging

import httpx

from app.ai.commands import format_model_status
from app.ai.openrouter import AINotConfigured, AIUnavailable, OpenRouterRouter
from app.config import Settings

KEYS = ("sk-or-fake-AAAA", "sk-or-fake-BBBB", "sk-or-fake-CCCC")
MODELS = ("model/one", "model/two")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def ok(text="hi"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def make(script, keys=KEYS, models=MODELS):
    """script(key_index, model, call_no) -> httpx.Response | Exception."""
    calls: list[tuple[int, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        key = request.headers["Authorization"].removeprefix("Bearer ")
        idx = keys.index(key)
        model = json.loads(request.content)["model"]
        calls.append((idx, model))
        result = script(idx, model, len(calls))
        if isinstance(result, Exception):
            raise result
        return result

    settings = Settings(
        telegram_bot_token="t",
        allowed_user_id=1,
        openrouter_api_keys=keys,
        openrouter_models=models,
        openrouter_cooldown_rate_limit_seconds=60,
        openrouter_cooldown_auth_seconds=900,
    )
    clock = Clock()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenRouterRouter(settings, client=client, clock=clock), calls, clock


def chat(router):
    return asyncio.run(router.chat([{"role": "user", "content": "x"}]))


def test_not_configured():
    r, _, _ = make(lambda *a: ok(), keys=(), models=MODELS)
    try:
        chat(r)
        assert False
    except AINotConfigured:
        pass
    assert not r.status().configured


def test_round_robin_order():
    r, calls, _ = make(lambda *a: ok())
    got = [chat(r).key_index for _ in range(5)]
    assert got == [0, 1, 2, 0, 1]
    assert all(m == "model/one" for _, m in calls)


def test_429_cooldown_then_recovery_and_next_key():
    r, calls, clock = make(lambda i, m, n: httpx.Response(429) if i == 0 else ok())
    assert chat(r).key_index == 1
    assert r.status().healthy_keys == 2
    calls.clear()
    chat(r)
    chat(r)
    assert all(i != 0 for i, _ in calls)  # key 0 skipped while cooling
    clock.now += 61
    assert r.status().healthy_keys == 3


def test_retry_after_extends_cooldown():
    r, _, clock = make(
        lambda i, m, n: httpx.Response(429, headers={"Retry-After": "300"}) if i == 0 else ok()
    )
    chat(r)
    clock.now += 100  # beyond default 60 but under 300
    assert r.status().healthy_keys == 2
    clock.now += 201
    assert r.status().healthy_keys == 3


def test_retry_after_smaller_than_default_uses_default():
    r, _, clock = make(
        lambda i, m, n: httpx.Response(429, headers={"Retry-After": "5"}) if i == 0 else ok()
    )
    chat(r)
    clock.now += 30
    assert r.status().healthy_keys == 2


def test_retry_after_invalid_ignored():
    r, _, clock = make(
        lambda i, m, n: httpx.Response(429, headers={"Retry-After": "soon"}) if i == 0 else ok()
    )
    chat(r)
    clock.now += 61
    assert r.status().healthy_keys == 3


def test_auth_failures_use_long_cooldown():
    for code in (401, 402):
        r, _, clock = make(lambda i, m, n, c=code: httpx.Response(c) if i == 0 else ok())
        assert chat(r).key_index == 1
        clock.now += 899
        assert r.status().healthy_keys == 2
        clock.now += 2
        assert r.status().healthy_keys == 3


def test_5xx_cooldown_and_next_key():
    r, _, clock = make(lambda i, m, n: httpx.Response(503) if i == 0 else ok())
    assert chat(r).key_index == 1
    clock.now += 61
    assert r.status().healthy_keys == 3


def test_timeout_and_network_error_cool_key():
    for exc in (httpx.ReadTimeout("t"), httpx.ConnectError("c")):
        r, _, clock = make(lambda i, m, n, e=exc: e if i == 0 else ok())
        assert chat(r).key_index == 1
        assert r.status().healthy_keys == 2
        clock.now += 61
        assert r.status().healthy_keys == 3


def test_400_404_fall_back_to_next_model_without_cooling():
    for code in (400, 404):
        r, calls, _ = make(lambda i, m, n, c=code: httpx.Response(c) if m == "model/one" else ok())
        res = chat(r)
        assert res.model == "model/two"
        assert r.status().healthy_keys == 3
        assert calls[0][1] == "model/one" and len([c for c in calls if c[1] == "model/one"]) == 1


def test_structured_or_reasoning_content_is_accepted():
    payloads = [
        {"choices": [{"message": {"content": [{"type": "text", "text": "halo"}]}}]},
        {"choices": [{"message": {"content": None, "reasoning": "dari reasoning"}}]},
        {"choices": [{"message": {"content": "", "reasoning_content": "cadangan"}}]},
    ]
    expected = ["halo", "dari reasoning", "cadangan"]
    for payload, text in zip(payloads, expected):
        r, _, _ = make(lambda i, m, n, p=payload: httpx.Response(200, json=p))
        assert chat(r).text == text


def test_http_200_error_payload_falls_back_to_next_model():
    bad = httpx.Response(200, json={"error": {"message": "provider failed", "code": 500}})
    r, _, _ = make(lambda i, m, n: bad if m == "model/one" else ok())
    assert chat(r).model == "model/two"


def test_empty_or_malformed_choices_fall_back_to_next_model():
    bad = [
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]}),
        httpx.Response(200, content=b"not json"),
    ]
    for b in bad:
        r, _, _ = make(lambda i, m, n, b=b: b if m == "model/one" else ok())
        assert chat(r).model == "model/two"


def test_model_fallback_after_all_keys_fail_for_first_model():
    # Every key 429s on model one: keys all cool, so model two has no healthy keys.
    r, calls, _ = make(lambda i, m, n: httpx.Response(429))
    try:
        chat(r)
        assert False
    except AIUnavailable:
        pass
    assert [c[1] for c in calls] == ["model/one"] * 3  # cooled keys not retried
    assert r.status().healthy_keys == 0


def test_total_failure_raises_and_records_no_success():
    r, _, _ = make(lambda i, m, n: httpx.Response(404))
    try:
        chat(r)
        assert False
    except AIUnavailable:
        pass
    s = r.status()
    assert s.last_success_model is None and s.last_success_at is None


def test_success_updates_status():
    r, _, _ = make(lambda *a: ok())
    chat(r)
    s = r.status()
    assert s.last_success_model == "model/one"
    assert s.last_success_at is not None


def test_no_keys_in_logs_or_model_output(caplog):
    caplog.set_level(logging.DEBUG)

    def script(i, m, n):
        return [
            httpx.Response(401),
            httpx.Response(429, headers={"Retry-After": "10"}),
            httpx.ConnectError("boom"),
            httpx.Response(500),
            httpx.Response(404),
        ][min(n - 1, 4)] if n <= 5 else ok()

    r, _, _ = make(script)
    for _ in range(3):
        try:
            chat(r)
        except AIUnavailable:
            pass
    text = format_model_status(r.status())
    assert "model/one" in text and "/3" in text
    blob = caplog.text + text + repr(r.status())
    for k in KEYS:
        assert k not in blob
    assert "key#" in caplog.text


def test_format_model_status_not_configured():
    r, _, _ = make(lambda *a: ok(), keys=(), models=())
    assert format_model_status(r.status()) == "AI belum dikonfigurasi."
