"""Property tests for the tool registry (personal-agent)."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

from hypothesis import given, settings, strategies as st

from app.agent.tools import (
    PendingSpec,
    Risk,
    Tool,
    ToolContext,
    ToolRegistry,
    validate_args,
)

ALPHA = "abcxyz 019"
KEYS = ["a", "b", "c", "d", "e", "f"]
SUFFIX = "… [dipotong]"


# ------------------------------------------------------------ schema strategy
@st.composite
def prop_specs(draw):
    kind = draw(st.sampled_from(["string", "integer", "number", "boolean", "array", "object"]))
    spec: dict = {"type": kind}
    if kind == "string":
        if draw(st.booleans()):
            spec["minLength"] = draw(st.integers(0, 4))
        if draw(st.booleans()):
            spec["maxLength"] = draw(st.integers(0, 8))
        if draw(st.booleans()):
            spec["enum"] = draw(st.lists(st.text(ALPHA, max_size=6), min_size=1, max_size=3))
    elif kind in ("integer", "number"):
        if draw(st.booleans()):
            spec["minimum"] = draw(st.integers(-20, 20))
        if draw(st.booleans()):
            spec["maximum"] = draw(st.integers(-20, 20))
        if draw(st.booleans()):
            spec["enum"] = draw(st.lists(st.integers(-20, 20), min_size=1, max_size=3))
    return spec


@st.composite
def schemas(draw):
    keys = draw(st.lists(st.sampled_from(KEYS), min_size=1, max_size=5, unique=True))
    props = {k: draw(prop_specs()) for k in keys}
    required = draw(st.lists(st.sampled_from(keys), unique=True, max_size=len(keys)))
    schema: dict = {"type": "object", "properties": props}
    if required or draw(st.booleans()):
        schema["required"] = required
    return schema


JUNK = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-30, 30),
    st.floats(-30, 30, allow_nan=False, allow_infinity=False),
    st.text(ALPHA, max_size=10),
    st.lists(st.integers(0, 3), max_size=3),
    st.dictionaries(st.sampled_from(KEYS), st.integers(0, 3), max_size=2),
)


def valid_value(spec: dict) -> st.SearchStrategy:
    kind = spec["type"]
    if "enum" in spec:
        return st.sampled_from(spec["enum"])
    if kind == "string":
        lo = spec.get("minLength", 0)
        hi = max(spec.get("maxLength", 8), lo)
        return st.text(ALPHA, min_size=lo, max_size=hi)
    if kind in ("integer", "number"):
        lo = spec.get("minimum", -20)
        hi = max(spec.get("maximum", 20), lo)
        return st.integers(lo, hi)
    if kind == "boolean":
        return st.booleans()
    if kind == "array":
        return st.lists(st.integers(0, 3), max_size=3)
    return st.dictionaries(st.sampled_from(KEYS), st.integers(0, 3), max_size=2)


@st.composite
def schema_and_args(draw):
    schema = draw(schemas())
    args: dict = {}
    for key, spec in schema["properties"].items():
        mode = draw(st.sampled_from(["valid", "valid", "junk", "absent"]))
        if mode == "valid":
            args[key] = draw(valid_value(spec))
        elif mode == "junk":
            args[key] = draw(JUNK)
    for extra in draw(st.lists(st.sampled_from(["u1", "u2", "zz"]), unique=True, max_size=2)):
        args[extra] = draw(JUNK)
    return schema, args


# ------------------------------------------------------------ independent oracle
def _is_int(v) -> bool:
    return type(v) is int


def _is_num(v) -> bool:
    return type(v) in (int, float)


def oracle_accepts(spec: dict, value) -> bool:
    kind = spec["type"]
    ok = {
        "string": lambda v: isinstance(v, str),
        "integer": _is_int,
        "number": _is_num,
        "boolean": lambda v: type(v) is bool,
        "array": lambda v: isinstance(v, list),
        "object": lambda v: isinstance(v, dict),
    }[kind](value)
    if not ok:
        return False
    if "enum" in spec and not any(value == e and type(e) is not bool for e in spec["enum"]):
        return False
    if kind == "string":
        if len(value) < spec.get("minLength", 0) or len(value) > spec.get("maxLength", 10**9):
            return False
    if kind in ("integer", "number"):
        if value < spec.get("minimum", float("-inf")) or value > spec.get("maximum", float("inf")):
            return False
    return True


def oracle(schema: dict, args: dict) -> bool:
    for req in schema.get("required", []):
        if req not in args:
            return False
    for key, spec in schema["properties"].items():
        if key in args and not oracle_accepts(spec, args[key]):
            return False
    return True


# Feature: personal-agent, Property 8: Argument validation
# **Validates: Requirements 3.4**
@settings(max_examples=300, deadline=None)
@given(schema_and_args())
def test_validate_args_matches_oracle(data):
    schema, args = data
    cleaned, err = validate_args(schema, args)
    if oracle(schema, args):
        assert err is None
        assert cleaned == {k: v for k, v in args.items() if k in schema["properties"]}
        assert all(k in schema["properties"] for k in cleaned)
    else:
        assert cleaned is None
        assert isinstance(err, str) and err.strip()


# Feature: personal-agent, Property 8: Argument validation
# **Validates: Requirements 3.4**
@settings(max_examples=100, deadline=None)
@given(st.booleans(), st.sampled_from(["integer", "number"]))
def test_booleans_never_accepted_as_numbers(flag, kind):
    schema = {"type": "object", "properties": {"n": {"type": kind}}, "required": ["n"]}
    cleaned, err = validate_args(schema, {"n": flag})
    assert cleaned is None and err


# Feature: personal-agent, Property 8: Argument validation
# **Validates: Requirements 3.4**
@settings(max_examples=100, deadline=None)
@given(st.one_of(st.none(), st.integers(), st.text(ALPHA, max_size=5), st.lists(st.integers(), max_size=2)))
def test_non_object_args_rejected(raw):
    cleaned, err = validate_args({"type": "object", "properties": {"a": {"type": "string"}}}, raw)
    assert cleaned is None and err and err.strip()


# ------------------------------------------------------------ registry helpers
def _ctx() -> ToolContext:
    return ToolContext(bot_data={}, bot=None, chat_id=1, now=datetime(2025, 1, 1))


def _run(coro):
    return asyncio.run(coro)


# Feature: personal-agent, Property 9: Output is bounded
# **Validates: Requirements 3.5**
@settings(max_examples=150, deadline=None)
@given(
    st.integers(0, 30000),
    st.text("abc xyz…\n", min_size=1, max_size=7),
    st.integers(500, 20000),
)
def test_output_is_bounded(length, seed, limit):
    text = (seed * (length // len(seed) + 1))[:length]

    async def handler(ctx, args):
        return text

    reg = ToolRegistry()
    reg.register(
        Tool("echo", "d", {"type": "object", "properties": {"note": {"type": "string"}}},
             Risk.READ, handler, "s")
    )
    out = _run(
        reg.execute(_ctx(), "echo", "{}", deadline=time.monotonic() + 100,
                    tool_timeout=10, output_chars=limit)
    )
    assert out.kind == "result"
    assert len(out.text) <= limit + len(SUFFIX)
    if len(text) <= limit:
        assert out.text == text
    else:
        assert out.text == text[:limit] + SUFFIX

    conf = _run(
        reg.run_confirmed(_ctx(), "echo", {}, tool_timeout=10, output_chars=limit)
    )
    assert len(conf.text) <= limit + len(SUFFIX)


# Feature: personal-agent, Property 11: Confirmation is one-time and enforced by code
# **Validates: Requirements 11.1, 11.3**
@settings(max_examples=150, deadline=None)
@given(
    risks=st.lists(st.sampled_from(list(Risk)), min_size=1, max_size=6),
    note=st.text(ALPHA, min_size=1, max_size=8),
    pad=st.booleans(),
)
def test_destructive_tools_need_confirmation(risks, note, pad):
    counts: dict[str, int] = {}
    reg = ToolRegistry()
    schema = {
        "type": "object",
        "properties": {"note": {"type": "string", "maxLength": 8}},
        "required": ["note"],
    }

    def make(name):
        async def handler(ctx, args):
            counts[name] += 1
            return "done " + args["note"]
        return handler

    for i, risk in enumerate(risks):
        name = f"tool_{i}"
        counts[name] = 0
        reg.register(Tool(name, "d", schema, risk, make(name), "s",
                          describe=lambda a: "ringkas " + a["note"]))

    payload = {"note": note}
    if pad:
        payload["unknown"] = 1
    raw = json.dumps(payload)

    for i, risk in enumerate(risks):
        name = f"tool_{i}"
        out = _run(reg.execute(_ctx(), name, raw, deadline=time.monotonic() + 100,
                               tool_timeout=10, output_chars=1000))
        if risk is Risk.DESTRUCTIVE:
            assert counts[name] == 0
            assert out.kind == "confirm"
            assert isinstance(out.pending, PendingSpec)
            assert out.pending.tool == name
            assert out.pending.args == {"note": note}
            assert out.pending.summary
            done = _run(reg.run_confirmed(_ctx(), name, out.pending.args,
                                          tool_timeout=10, output_chars=1000))
            assert done.kind == "result" and done.text == "done " + note
            assert counts[name] == 1
        else:
            assert out.kind == "result"
            assert counts[name] == 1

    # execute alone never runs a destructive handler, even when called again
    for i, risk in enumerate(risks):
        if risk is Risk.DESTRUCTIVE:
            name = f"tool_{i}"
            _run(reg.execute(_ctx(), name, raw, deadline=time.monotonic() + 100,
                             tool_timeout=10, output_chars=1000))
            assert counts[name] == 1
