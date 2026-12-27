"""MCP Streamable HTTP reverse proxy with policy enforcement and response rewriting."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from gateway import audit, drive_route, policy
from gateway.auth import Principal, bearer_token, challenge_response, resolve_principal
from gateway.jsonrpc import (
    INVALID_REQUEST, ParseFailure, error_response, id_key, is_request, parse_body,
)
from gateway.rewrite import RewriteError, Targets, rewrite_json_body, rewrite_sse
from gateway.security import BodyTooLarge, read_body

log = logging.getLogger("gateway.proxy")
FORWARD_REQUEST = ("content-type", "accept", "mcp-session-id", "mcp-protocol-version", "last-event-id")
FORWARD_RESPONSE = ("content-type", "mcp-session-id", "mcp-protocol-version", "cache-control")
MAX_REWRITE_BYTES = 4 * 1024 * 1024
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")


def _host_ok(request: Request) -> bool:
    host = request.headers.get("host", "").lower()
    allowed = urlsplit(request.app.state.settings.public_base_url).netloc.lower()
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return host == allowed or name in LOCAL_HOSTS or host in LOCAL_HOSTS


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    return origin is None or origin.rstrip("/").lower() in (
        o.lower() for o in request.app.state.settings.allowed_origins
    )


def _refusals(settings: Any, messages: list[Any]) -> list[tuple[Any, int, str] | None]:
    out: list[tuple[Any, int, str] | None] = []
    for msg in messages:
        problem = policy.check_message(settings, msg)
        out.append((msg.get("id") if isinstance(msg, dict) else None, *problem) if problem else None)
    return out


def _local_answer(messages: list[Any], refusals: list[Any], batch: bool) -> Response:
    """Answer locally. A batch with any refused item is refused whole, one error per request item."""
    errors = []
    for msg, refusal in zip(messages, refusals, strict=True):
        if not isinstance(msg, dict):
            errors.append(error_response(None, refusal[1], refusal[2]))
        elif is_request(msg):
            code, text = (refusal[1], refusal[2]) if refusal else (INVALID_REQUEST, "Batch rejected")
            errors.append(error_response(msg["id"], code, text))
    if not errors:
        return Response(status_code=202)
    return JSONResponse(errors if batch else errors[0])


def _describe(msg: Any) -> str:
    if not isinstance(msg, dict):
        return "non-object"
    params = msg.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    return f"{str(msg.get('method'))[:48]} {str(name)[:48] if name is not None else ''}".strip()


def _targets(messages: list[Any]) -> Targets:
    return {id_key(m["id"]): m["method"] for m in messages
            if is_request(m) and m["method"] in ("initialize", "tools/list")}


def _upstream_headers(request: Request, api_key: str) -> dict[str, str]:
    headers = {k: v for k, v in request.headers.items() if k in FORWARD_REQUEST}
    headers["authorization"] = f"Bearer {api_key}"
    headers["accept-encoding"] = "identity"  # we never forward Content-Encoding
    return headers


def _response_headers(upstream: httpx.Response) -> dict[str, str]:
    return {k: v for k, v in upstream.headers.items() if k.lower() in FORWARD_RESPONSE}


def _bad_gateway() -> Response:
    return JSONResponse({"error": "upstream_error"}, status_code=502, headers={"Cache-Control": "no-store"})


async def _stream_close(chunks: AsyncIterator[bytes], upstream: httpx.Response) -> AsyncIterator[bytes]:
    try:
        async for chunk in chunks:
            yield chunk
    finally:
        await upstream.aclose()


async def _forward(request: Request, body: bytes, targets: Targets, restricted: bool,
                   extra_tools: Any = None) -> Response:
    """``extra_tools`` is a list or an awaitable list; an awaitable is resolved only once Hindsight answered."""
    state = request.app.state
    settings = state.settings
    read = settings.upstream_sse_read_timeout if request.method == "GET" else settings.upstream_read_timeout
    timeout = httpx.Timeout(settings.upstream_read_timeout, connect=settings.upstream_connect_timeout, read=read)
    req = state.upstream.build_request(
        request.method, settings.upstream_mcp_url, headers=_upstream_headers(request, settings.upstream_api_key),
        content=body if request.method == "POST" else None, timeout=timeout,
    )
    try:
        upstream = await state.upstream.send(req, stream=True)
    except httpx.TimeoutException:
        log.warning("upstream timeout")
        return JSONResponse({"error": "upstream_timeout"}, status_code=504)
    except httpx.HTTPError as exc:
        log.warning("upstream unreachable: %s", type(exc).__name__)
        return _bad_gateway()
    if upstream.status_code in (401, 403):
        await upstream.aclose()
        log.warning("upstream rejected the gateway credential (status %s)", upstream.status_code)
        return _bad_gateway()
    headers = _response_headers(upstream)
    ctype = upstream.headers.get("content-type", "").lower()
    strict = restricted and "tools/list" in targets.values()
    if strict and not ctype.startswith(("application/json", "text/event-stream")):
        await upstream.aclose()
        log.warning("tools/list response has unexpected content type; refused")
        return _bad_gateway()
    if isinstance(extra_tools, asyncio.Future):
        # An error answer is passed through unchanged, so it must not wait for the drive list.
        extra_tools = await extra_tools if upstream.status_code < 400 else None
    if targets and ctype.startswith("application/json"):
        try:
            content = await upstream.aread()
        finally:
            await upstream.aclose()
        if len(content) > MAX_REWRITE_BYTES:
            return _bad_gateway()
        headers.pop("content-length", None)
        try:
            out = rewrite_json_body(settings, restricted, targets, content, complete=upstream.status_code < 400,
                                   extra_tools=extra_tools)
        except RewriteError:
            log.warning("tools/list response could not be rewritten; refused")
            return _bad_gateway()
        return Response(out, status_code=upstream.status_code, headers=headers)
    chunks: AsyncIterator[bytes] = upstream.aiter_bytes()
    if targets and ctype.startswith("text/event-stream"):
        chunks = rewrite_sse(settings, restricted, targets, upstream.aiter_bytes(), extra_tools)
    if ctype.startswith("text/event-stream"):
        headers["x-accel-buffering"] = "no"
    return StreamingResponse(_stream_close(chunks, upstream), status_code=upstream.status_code, headers=headers)


async def _read_messages(request: Request) -> tuple[bytes, list[Any], bool] | Response:
    try:
        body = await read_body(request, request.app.state.settings.max_request_body_bytes)
    except BodyTooLarge:
        return JSONResponse({"error": "request_too_large"}, status_code=413)
    try:
        messages, batch = parse_body(body)
    except ParseFailure as exc:
        return JSONResponse(error_response(None, exc.code, exc.message), status_code=400)
    return body, messages, batch


async def _forward_with_lms(request: Request, body: bytes, messages: list[Any], restricted: bool) -> Response:
    """Forward to Hindsight; a restricted tools/list also gets the LMS tools appended."""
    targets = _targets(messages)
    extra: Any = None
    if restricted and request.app.state.settings.drive_upstream_enabled and "tools/list" in targets.values():
        extra = drive_route.start_lms_tools(request)  # runs concurrently with the Hindsight request
    try:
        return await _forward(request, body, targets, restricted, extra)
    finally:
        await drive_route.settle(extra)  # Hindsight failed or the client left: cancel and reap


async def _serve_post(request: Request, principal: Principal, restricted: bool) -> Response:
    settings = request.app.state.settings
    parsed = await _read_messages(request)
    if isinstance(parsed, Response):
        return parsed
    body, messages, batch = parsed
    started = time.monotonic()
    if restricted:
        refusals = _refusals(settings, messages)
        if any(refusals):
            for msg, r in zip(messages, refusals, strict=True):
                if r:
                    log.info("blocked message: %s", _describe(msg))
            audit.record_messages(settings, principal, messages, "denied", 0)
            return _local_answer(messages, refusals, batch)
    if restricted and any(drive_route.is_drive_call(settings, m) for m in messages):
        async def forward(req: Request, fbody: bytes, rest: list[Any]) -> Response:
            return await _timed_hindsight(req, principal, fbody, rest, True, time.monotonic())
        return await drive_route.serve(request, messages, batch, principal, forward)
    return await _timed_hindsight(request, principal, body, messages, restricted, started)


async def _timed_hindsight(request: Request, principal: Principal, body: bytes, messages: list[Any],
                           restricted: bool, started: float) -> Response:
    response = await _forward_with_lms(request, body, messages, restricted)
    result = "ok" if response.status_code < 400 else "error"
    audit.record_messages(request.app.state.settings, principal, messages, result,
                          int((time.monotonic() - started) * 1000))
    return response


async def mcp_endpoint(request: Request) -> Response:
    settings = request.app.state.settings
    if not _host_ok(request) or not _origin_ok(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    principal: Principal | None = resolve_principal(request)
    if principal is None:
        return challenge_response(settings, bearer_token(request) is not None)
    request.scope.setdefault("state", {})["client"] = principal.label
    restricted = policy.is_restricted(settings, principal)
    if request.method == "POST":
        return await _serve_post(request, principal, restricted)
    return await _forward(request, b"", {}, restricted)


routes = [Route("/mcp", mcp_endpoint, methods=["POST", "GET", "DELETE"]),
          Route("/mcp/", mcp_endpoint, methods=["POST", "GET", "DELETE"])]
