import asyncio
import time
from datetime import datetime

import pytest

from app.agent.tools import (
    Risk, Tool, ToolContext, ToolRegistry, validate_args,
)

CTX = ToolContext(bot_data={}, bot=None, chat_id=1, now=datetime(2025, 1, 1), mode="chat")
KW = dict(tool_timeout=5.0, output_chars=100)


def dl(s=30.0):
    return time.monotonic() + s


def mk(name="t", schema=None, risk=Risk.READ, handler=None, describe=None):
    calls = []

    async def h(ctx, args):
        calls.append(args)
        return "ok"

    return Tool(
        name=name, description="d",
        schema=schema or {"type": "object", "properties": {"note": {"type": "string"}}},
        risk=risk, handler=handler or h, status="s", describe=describe,
    ), calls


def reg_with(tool):
    r = ToolRegistry()
    r.register(tool)
    return r


@pytest.mark.parametrize("typ,good,bad", [
    ("string", "a", 1), ("integer", 3, 3.5), ("integer", 3, True),
    ("number", 2.5, "x"), ("number", 1, False), ("boolean", True, 1),
    ("array", [1], {}), ("object", {}, []),
])
def test_type_checks(typ, good, bad):
    s = {"type": "object", "properties": {"x": {"type": typ}}}
    assert validate_args(s, {"x": good}) == ({"x": good}, None)
    cleaned, err = validate_args(s, {"x": bad})
    assert cleaned is None and err.startswith("Argumen tidak valid: x")


def test_enum_len_range_required_unknown():
    s = {"type": "object", "required": ["a"], "properties": {
        "a": {"type": "string", "enum": ["p", "q"]},
        "s": {"type": "string", "minLength": 2, "maxLength": 3},
        "n": {"type": "integer", "minimum": 1, "maximum": 5}}}
    assert validate_args(s, {"a": "p", "zzz": 1}) == ({"a": "p"}, None)
    assert validate_args(s, {})[1] == "Argumen tidak valid: a wajib diisi"
    assert validate_args(s, {"a": "r"})[0] is None
    assert validate_args(s, {"a": "p", "s": "a"})[0] is None
    assert validate_args(s, {"a": "p", "s": "abcd"})[0] is None
    assert validate_args(s, {"a": "p", "n": 0})[0] is None
    assert validate_args(s, {"a": "p", "n": 6})[0] is None
    assert validate_args(s, {"a": "p", "n": 5, "s": "ab"})[0] == {"a": "p", "n": 5, "s": "ab"}


def test_nested():
    s = {"type": "object", "properties": {
        "o": {"type": "object", "required": ["k"], "properties": {"k": {"type": "integer"}}},
        "l": {"type": "array", "items": {"type": "integer", "minimum": 1}}}}
    assert validate_args(s, {"o": {"k": 1}, "l": [1, 2]})[1] is None
    c, e = validate_args(s, {"o": {}})
    assert c is None and "o.k" in e
    c, e = validate_args(s, {"l": [1, 0]})
    assert c is None and "l[1]" in e
    c, e = validate_args(s, {"l": [1, "x"]})
    assert c is None and "l[1]" in e


def test_register_rules():
    r = ToolRegistry()
    t, _ = mk()
    r.register(t)
    with pytest.raises(ValueError):
        r.register(t)
    for bad in ["", "Abc", "1a", "a-b", "a" * 65]:
        with pytest.raises(ValueError):
            r.register(mk(name=bad)[0])
    r.register(mk(name="a" * 64)[0])
    with pytest.raises(ValueError):
        r.register(mk(name="x", schema={"type": "array"})[0])
    assert r.get("t") is t and r.get("nope") is None
    assert len(r.tools) == 2


def test_unknown_and_bad_json():
    asyncio.run(_test_unknown_and_bad_json())


async def _test_unknown_and_bad_json():
    r = reg_with(mk()[0])
    o = await r.execute(CTX, "nope", "{}", deadline=dl(), **KW)
    assert o.kind == "error"
    for raw in ["{bad", "[1]", "5"]:
        o = await r.execute(CTX, "t", raw, deadline=dl(), **KW)
        assert o.kind == "error"
    o = await r.execute(CTX, "t", "", deadline=dl(), **KW)
    assert o.kind == "result" and o.text == "ok"


def test_invalid_args_error_text():
    asyncio.run(_test_invalid_args_error_text())


async def _test_invalid_args_error_text():
    t, calls = mk(schema={"type": "object", "required": ["q"], "properties": {"q": {"type": "string"}}})
    o = await reg_with(t).execute(CTX, "t", '{"q": 1}', deadline=dl(), **KW)
    assert o.kind == "error" and o.text.startswith("Argumen tidak valid: q") and not calls


def test_destructive_confirm_and_run_confirmed():
    asyncio.run(_test_destructive_confirm_and_run_confirmed())


async def _test_destructive_confirm_and_run_confirmed():
    t, calls = mk(risk=Risk.DESTRUCTIVE, describe=lambda a: f"hapus {a['note']}")
    r = reg_with(t)
    o = await r.execute(CTX, "t", '{"note": "x", "extra": 1}', deadline=dl(), **KW)
    assert o.kind == "confirm" and not calls
    assert o.pending.tool == "t" and o.pending.args == {"note": "x"}
    assert o.pending.summary == "hapus x"
    o2 = await r.run_confirmed(CTX, "t", o.pending.args, **KW)
    assert o2.kind == "result" and calls == [{"note": "x"}]
    bad = await r.run_confirmed(CTX, "t", {"note": 1}, **KW)
    assert bad.kind == "error"


def test_default_summary():
    asyncio.run(_test_default_summary())


async def _test_default_summary():
    t, _ = mk(risk=Risk.DESTRUCTIVE)
    o = await reg_with(t).execute(CTX, "t", "{}", deadline=dl(), **KW)
    assert o.pending.summary


def test_timeout_and_no_time_left():
    asyncio.run(_test_timeout_and_no_time_left())


async def _test_timeout_and_no_time_left():
    async def slow(ctx, args):
        await asyncio.sleep(5)
        return "late"

    r = reg_with(mk(handler=slow)[0])
    o = await r.execute(CTX, "t", "{}", deadline=dl(), tool_timeout=0.05, output_chars=100)
    assert o.kind == "error" and "waktu habis" in o.text
    o = await r.execute(CTX, "t", "{}", deadline=dl(0.05), tool_timeout=10, output_chars=100)
    assert o.kind == "error"
    o = await r.execute(CTX, "t", "{}", deadline=time.monotonic() - 1, **KW)
    assert o.kind == "error" and "waktu habis" in o.text


def test_handler_exception_not_leaked(caplog):
    asyncio.run(_test_handler_exception_not_leaked(caplog))


async def _test_handler_exception_not_leaked(caplog):
    async def boom(ctx, args):
        raise RuntimeError("secret-token-123")

    r = reg_with(mk(handler=boom)[0])
    with caplog.at_level("DEBUG"):
        o = await r.execute(CTX, "t", '{"note": "private"}', deadline=dl(), **KW)
    assert o.kind == "error" and "secret" not in o.text
    assert "secret-token-123" not in caplog.text and "private" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_output_cut():
    asyncio.run(_test_output_cut())


async def _test_output_cut():
    async def big(ctx, args):
        return "x" * 500

    r = reg_with(mk(handler=big)[0])
    o = await r.execute(CTX, "t", "{}", deadline=dl(), tool_timeout=5, output_chars=50)
    suffix = "… [dipotong]"
    assert o.text == "x" * 50 + suffix and len(o.text) == 50 + len(suffix)


def test_openai_tools_filtering():
    r = ToolRegistry()
    r.register(mk(name="a")[0])
    r.register(mk(name="b", risk=Risk.DESTRUCTIVE)[0])
    r.register(mk(name="c", risk=Risk.WRITE)[0])
    assert [x["function"]["name"] for x in r.openai_tools(allow_destructive=False)] == ["a", "c"]
    full = r.openai_tools(allow_destructive=True)
    assert [x["function"]["name"] for x in full] == ["a", "b", "c"]
    assert full[0]["type"] == "function"
    assert set(full[0]["function"]) == {"name", "description", "parameters"}



