"""Read-only Moodle REST client for live LMS lookups.

Adapted from gerbang-bot app/lms/client.py. Only ``ALLOWED_FUNCTIONS`` can be
called; anything else raises before any I/O. The token travels only in the POST body.
Redirects are never followed, requests are bounded by a semaphore and a response size
cap, and exceptions carry an Indonesian user message but never the token, a URL or the
response body.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

USER_AGENT = "drive-mcp-server/lms-live-readonly"
REST_PATH = "/webservice/rest/server.php"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "core_webservice_get_site_info",
        "core_enrol_get_users_courses",
        "core_course_get_contents",
        "core_course_get_courses_by_field",
        "core_calendar_get_action_events_by_timesort",
        "core_course_get_enrolled_courses_by_timeline_classification",
        "mod_assign_get_assignments",
        "mod_assign_get_submission_status",
        "mod_forum_get_forums_by_courses",
        "mod_forum_get_forum_discussions",
        "mod_quiz_get_quizzes_by_courses",
        "gradereport_user_get_grade_items",
    }
)
TOKEN_ERROR_CODES: frozenset[str] = frozenset(
    {"invalidtoken", "invalidtokensession", "usernotfullysetup", "suspended"}
)
MSG_TOKEN = "Token LMS tidak valid atau kedaluwarsa. Minta pemilik memperbarui token."
MSG_UNAVAILABLE = "Layanan LMS sedang tidak dapat dihubungi. Coba lagi nanti."


class LmsLiveError(Exception):
    """Failure with a safe Indonesian message in ``user_message``."""

    def __init__(self, user_message: str, code: str = "") -> None:
        self.user_message = user_message
        self.code = code
        super().__init__(user_message)


class LmsFunctionNotAllowed(LmsLiveError):
    """A function outside the read-only allowlist was requested."""

    def __init__(self) -> None:
        super().__init__("Fungsi LMS ini tidak diizinkan.", "notallowed")


def same_origin(url: str, base_url: str) -> bool:
    """True when ``url`` is https on exactly the host and port of ``base_url``."""
    try:
        a, b = urlsplit(url), urlsplit(base_url)
        return (
            a.scheme == "https"
            and not a.username
            and bool(a.hostname)
            and a.hostname.lower() == (b.hostname or "").lower()
            and (a.port or 443) == (b.port or 443)
        )
    except ValueError:
        return False


def flatten(params: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten nested params to Moodle's ``a[0][b]=c`` form."""
    out: dict[str, str] = {}
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, Mapping):
            out.update(flatten(value, name))
        elif isinstance(value, (list, tuple)):
            out.update(flatten({str(i): v for i, v in enumerate(value)}, name))
        elif isinstance(value, bool):
            out[name] = "1" if value else "0"
        elif value is not None:
            out[name] = str(value)
    return out


def check_payload(payload: Any) -> Any:
    """Map Moodle's in-band error objects to LmsLiveError."""
    if isinstance(payload, dict) and ("exception" in payload or "errorcode" in payload):
        code = str(payload.get("errorcode") or payload.get("exception") or "unknown")
        if code in TOKEN_ERROR_CODES:
            raise LmsLiveError(MSG_TOKEN, code)
        raise LmsLiveError(MSG_UNAVAILABLE, code)
    return payload


class LiveClient:
    """Async client. Pass ``transport`` (e.g. ``httpx.MockTransport``) in tests."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 20.0,
        concurrency: int = 2,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.limiter = asyncio.Semaphore(max(1, concurrency))
        self._max_bytes = max_response_bytes
        self.http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(float(timeout)),
            headers={"User-Agent": USER_AGENT},
            transport=transport,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def call(self, function: str, params: Mapping[str, Any] | None = None) -> Any:
        """Call one allowlisted read-only function and return the decoded JSON."""
        if function not in ALLOWED_FUNCTIONS:
            raise LmsFunctionNotAllowed()
        body = {
            "wstoken": self.token,
            "wsfunction": function,
            "moodlewsrestformat": "json",
            **flatten(params or {}),
        }
        async with self.limiter:
            raw = await self._post(body)
        try:
            return check_payload(json.loads(raw))
        except ValueError:
            raise LmsLiveError(MSG_UNAVAILABLE, "badjson") from None

    async def _post(self, body: dict[str, str]) -> bytes:
        chunks: list[bytes] = []
        total = 0
        try:
            async with self.http.stream("POST", REST_PATH, data=body) as response:
                if response.status_code != 200:
                    raise LmsLiveError(MSG_UNAVAILABLE, f"http{response.status_code}")
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > self._max_bytes:
                        raise LmsLiveError(MSG_UNAVAILABLE, "toolarge")
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise LmsLiveError(MSG_UNAVAILABLE, type(exc).__name__) from None
        return b"".join(chunks)
