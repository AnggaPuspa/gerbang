"""Serving LMS tools from the drive upstream inside the gateway's /mcp endpoint."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from gateway import audit
from gateway.auth import Principal
from gateway.drive_upstream import DriveUnavailable
from gateway.jsonrpc import INVALID_PARAMS, error_response, id_key, is_request
from gateway.lms_policy import bucket_for, is_lms_tool, shape_tools
from gateway.sse import SSEParser, event_data

log = logging.getLogger("gateway.drive")
UNAVAILABLE = "Layanan LMS sedang tidak tersedia, coba lagi nanti."


def is_drive_call(settings: Any, msg: Any) -> bool:
    if not isinstance(msg, dict) or msg.get("method") != "tools/call":
        return False
    params = msg.get("params")
    return isinstance(params, dict) and is_lms_tool(settings, params.get("name"))


def _tool_error(msg_id: Any, text: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": text}], "isError": True}}


def _outcome(answer: dict[str, Any]) -> str:
    result = answer.get("result")
    return "error" if "error" in answer or (isinstance(result, dict) and result.get("isError") is True) else "ok"


async def _answer(state: Any, principal: Principal, msg: dict[str, Any]) -> tuple[dict[str, Any], str]:
    params = msg["params"]
    name, args = params["name"], params.get("arguments")
    if args is not None and not isinstance(args, dict):
        return error_response(msg["id"], INVALID_PARAMS, "Invalid params"), "denied"
    wait = state.lms_limiter.check(principal.label, bucket_for(state.settings, name))
    if wait is not None:
        return _tool_error(msg["id"], f"Terlalu banyak permintaan LMS. Coba lagi dalam {wait} detik."), "limited"
    try:
        out = await state.drive.call_tool(name, args)
    except DriveUnavailable:
        log.warning("drive upstream unavailable for an LMS call")
        return _tool_error(msg["id"], UNAVAILABLE), "error"
    answer = {"jsonrpc": "2.0", "id": msg["id"], **out}
    return answer, _outcome(answer)


async def _serve_item(state: Any, principal: Principal, msg: dict[str, Any]) -> dict[str, Any] | None:
    if not is_request(msg):
        return None  # a tools/call notification has no answer and is not executed
    started = time.monotonic()
    answer, result = await _answer(state, principal, msg)
    audit.record(principal=principal.kind, client=principal.label, upstream="drive",
                 name=msg["params"]["name"], known=True, result=result,
                 duration_ms=int((time.monotonic() - started) * 1000))
    return answer


async def lms_tools(request: Request) -> list[dict[str, Any]]:
    """Shaped LMS tool entries for tools/list. Any drive failure yields an empty list and a warning."""
    state = request.app.state
    try:
        return shape_tools(state.settings, await state.drive.list_tools())
    except DriveUnavailable:
        log.warning("drive tool list unavailable; serving Hindsight tools only")
        return []


def start_lms_tools(request: Request) -> "list[dict[str, Any]] | asyncio.Task[list[dict[str, Any]]]":
    """Begin fetching the LMS tools. A fresh cache answers at once without starting a task; otherwise a task
    runs while Hindsight answers. The caller must await it or call ``settle``."""
    state = request.app.state
    cached = state.drive.cached_tools()
    if cached is not None:
        return shape_tools(state.settings, cached)
    return asyncio.create_task(lms_tools(request))


async def settle(pending: Any) -> None:
    """Stop and reap a task from ``start_lms_tools`` that nobody needs any more (no leaked task or error)."""
    if isinstance(pending, asyncio.Task):
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


def _events(body: bytes, ctype: str) -> list[Any] | None:
    if not body.strip():
        return []
    try:
        if ctype.startswith("application/json"):
            data = json.loads(body)
            return data if isinstance(data, list) else [data]
        if ctype.startswith("text/event-stream"):
            parser = SSEParser()
            raws = [*parser.feed(body), parser.rest()]
            return [json.loads(p) for p in (event_data(r) for r in raws if r) if p]
    except ValueError:
        return None
    return None


async def _collect(resp: Response) -> bytes:
    if not hasattr(resp, "body_iterator"):
        return bytes(resp.body)
    return b"".join([chunk async for chunk in resp.body_iterator])  # type: ignore[attr-defined]


async def serve(request: Request, messages: list[Any], batch: bool, principal: Principal,
                forward: Any) -> Response:
    """Answer LMS tools/call items from the drive and forward the rest to Hindsight as one batch."""
    state = request.app.state
    drive_idx = [i for i, m in enumerate(messages) if is_drive_call(state.settings, m)]
    rest = [m for i, m in enumerate(messages) if i not in drive_idx]
    answers: dict[str, Any] = {}
    if rest:
        resp = await forward(request, json.dumps(rest).encode(), rest)
        raw = await _collect(resp)
        events = _events(raw, resp.headers.get("content-type", "").lower()) if resp.status_code in (200, 202) else None
        if events is None:
            headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
            return Response(raw, status_code=resp.status_code, headers=headers)
        answers = {id_key(e["id"]): e for e in events if isinstance(e, dict) and "id" in e}
    results = await asyncio.gather(*(_serve_item(state, principal, messages[i]) for i in drive_idx))
    for i, answer in zip(drive_idx, results, strict=True):
        if answer is not None:
            answers[id_key(messages[i]["id"])] = answer
    ordered = [answers[id_key(m["id"])] for m in messages if is_request(m) and id_key(m["id"]) in answers]
    if not ordered:
        return Response(status_code=202)
    return JSONResponse(ordered if batch else ordered[0])
