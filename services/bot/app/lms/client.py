"""Moodle REST client: read-only by default, with a tiny guarded write path.

The token travels only in the POST body. ``call`` only accepts ``ALLOWED_FUNCTIONS``
(read-only); the few submission writes in ``WRITE_FUNCTIONS`` go through
``call_write`` (a single attempt, never retried). Anything else raises before a
request is made. Requests are
sequential, time-limited and retried with exponential backoff plus jitter.
Errors never include the token or the response body.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import urlsplit

import httpx

from app.lms.config import LmsConfig

logger = logging.getLogger(__name__)

USER_AGENT = "gerbang-bot/lms-readonly (+personal study assistant)"
REST_PATH = "/webservice/rest/server.php"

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
WRITE_FUNCTIONS: frozenset[str] = frozenset(
    {
        "core_files_get_unused_draft_itemid",
        "mod_assign_save_submission",
        "mod_assign_submit_for_grading",
    }
)
UPLOAD_PATH = "/webservice/upload.php"
TOKEN_ERROR_CODES: frozenset[str] = frozenset(
    {"invalidtoken", "invalidtokensession", "usernotfullysetup", "suspended"}
)
MAX_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 1.0
MIN_REQUEST_GAP_SECONDS = 0.3


class LmsError(Exception):
    """Base class. Messages are safe to log (no token, no response body)."""


class LmsTokenError(LmsError):
    """The token is invalid, expired or the account is not usable."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"token rejected ({code})")


class LmsApiError(LmsError):
    """Moodle answered with an error that is not a token problem."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail  # Moodle's own message; safe to show, never logged
        super().__init__(f"moodle error ({code})")


class LmsNetworkError(LmsError):
    """Timeout, connection failure, HTTP 5xx or an unreadable response."""


class LmsFunctionNotAllowed(LmsError):
    """A call outside the read-only allowlist was attempted."""


class LmsDownloadRefused(LmsError):
    """A file download was refused (foreign host, too large, bad status)."""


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


def _flatten(params: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten nested params to Moodle's ``a[0][b]=c`` form."""
    out: dict[str, str] = {}
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, Mapping):
            out.update(_flatten(value, name))
        elif isinstance(value, (list, tuple)):
            out.update(_flatten({str(i): v for i, v in enumerate(value)}, name))
        elif isinstance(value, bool):
            out[name] = "1" if value else "0"
        elif value is not None:
            out[name] = str(value)
    return out


class MoodleClient:
    """Async client. Pass ``transport`` (e.g. ``httpx.MockTransport``) in tests."""

    def __init__(
        self,
        config: LmsConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._config = config
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            timeout=httpx.Timeout(float(config.request_timeout_seconds)),
            headers={"User-Agent": USER_AGENT},
            transport=transport,
            follow_redirects=False,
        )
        self._sleep = sleep
        self._jitter = jitter
        self._lock = asyncio.Lock()  # sequential requests only

    @property
    def base_url(self) -> str:
        return self._config.base_url

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(self, function: str, params: Mapping[str, Any] | None = None) -> Any:
        """Call an allowlisted read-only function and return the decoded JSON."""
        if function not in ALLOWED_FUNCTIONS:
            raise LmsFunctionNotAllowed(f"function not allowed: {function}")
        body = {
            "wstoken": self._config.token,
            "wsfunction": function,
            "moodlewsrestformat": "json",
            **_flatten(params or {}),
        }
        async with self._lock:
            return await self._post_with_retry(function, body)

    async def call_write(self, function: str, params: Mapping[str, Any] | None = None) -> Any:
        """Call one allowlisted write function. One attempt, no retry (not idempotent)."""
        if function not in WRITE_FUNCTIONS:
            raise LmsFunctionNotAllowed(f"function not allowed: {function}")
        body = {
            "wstoken": self._config.token,
            "wsfunction": function,
            "moodlewsrestformat": "json",
            **_flatten(params or {}),
        }
        async with self._lock:
            await self._sleep(MIN_REQUEST_GAP_SECONDS)
            try:
                response = await self._http.post(REST_PATH, data=body)
            except httpx.HTTPError as exc:
                raise LmsNetworkError(f"{function} failed ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise LmsNetworkError(f"{function} failed (http {response.status_code})")
        try:
            payload = response.json()
        except ValueError:
            raise LmsNetworkError(f"{function} returned invalid json") from None
        return _check_payload(payload)

    async def upload_draft(self, fh: Any, filename: str, *, itemid: int = 0) -> int:
        """Stream one file to the user's draft area and return the draft itemid.

        ``fh`` is a binary file object; httpx streams it, so the file is never
        fully loaded in memory. Only the Moodle host is contacted.
        """
        data = {"token": self._config.token, "itemid": str(itemid), "filepath": "/"}
        async with self._lock:
            await self._sleep(MIN_REQUEST_GAP_SECONDS)
            try:
                response = await self._http.post(
                    UPLOAD_PATH,
                    data=data,
                    files={"file_1": (filename, fh, "application/octet-stream")},
                    timeout=httpx.Timeout(30.0, read=300.0, write=300.0),
                )
            except httpx.HTTPError as exc:
                raise LmsNetworkError(f"upload failed ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise LmsNetworkError(f"upload failed (http {response.status_code})")
        try:
            payload = response.json()
        except ValueError:
            raise LmsNetworkError("upload returned invalid json") from None
        payload = _check_payload(payload)
        if isinstance(payload, list) and payload and isinstance(payload[0], dict):
            try:
                return int(payload[0]["itemid"])
            except (KeyError, TypeError, ValueError):
                pass
        raise LmsApiError("uploadfailed")

    async def _post_with_retry(self, function: str, body: dict[str, str]) -> Any:
        last: str = "unknown"
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
                await self._sleep(delay + self._jitter())
            else:
                await self._sleep(MIN_REQUEST_GAP_SECONDS)
            try:
                response = await self._http.post(REST_PATH, data=body)
            except httpx.HTTPError as exc:
                last = type(exc).__name__
                continue
            if response.status_code >= 500 or response.status_code == 429:
                last = f"http {response.status_code}"
                continue
            if response.status_code != 200:
                raise LmsApiError(f"http{response.status_code}")
            try:
                payload = response.json()
            except ValueError:
                last = "invalid json"
                continue
            return _check_payload(payload)
        logger.warning("lms request failed: function=%s reason=%s", function, last)
        raise LmsNetworkError(f"{function} failed after retries ({last})")

    async def download_file(
        self, url: str, max_bytes: int, sink: Callable[[bytes], Any] | None = None
    ) -> bytes:
        """Download one Moodle file. Not a web-service call, so it is guarded here.

        Only https URLs on the LMS host are allowed. The token is sent in the
        POST body, redirects are not followed and the size is capped while
        streaming. With ``sink`` each chunk is handed over and nothing is kept in
        memory (returns ``b""``). The URL and token are never logged.
        """
        if not same_origin(url, self._config.base_url):
            raise LmsDownloadRefused("foreign host")
        body = {"token": self._config.token}
        chunks: list[bytes] = []
        total = 0
        async with self._lock:
            await self._sleep(MIN_REQUEST_GAP_SECONDS)
            try:
                async with self._http.stream("POST", url, data=body) as response:
                    if response.status_code != 200:
                        raise LmsDownloadRefused(f"http {response.status_code}")
                    declared = response.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > max_bytes:
                        raise LmsDownloadRefused("too large")
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise LmsDownloadRefused("too large")
                        if sink is not None:
                            sink(chunk)
                        else:
                            chunks.append(chunk)
            except httpx.HTTPError as exc:
                raise LmsNetworkError(f"download failed ({type(exc).__name__})") from None
        return b"".join(chunks)

    # --- Typed helpers -----------------------------------------------------

    async def site_info(self) -> dict[str, Any]:
        data = await self.call("core_webservice_get_site_info")
        return data if isinstance(data, dict) else {}

    async def users_courses(self, user_id: int) -> list[dict[str, Any]]:
        data = await self.call("core_enrol_get_users_courses", {"userid": user_id})
        return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []

    async def courses_by_ids(self, ids: list[int]) -> list[dict[str, Any]]:
        """Course details (custom fields, contacts) for up to a few dozen course ids."""
        if not ids:
            return []
        data = await self.call(
            "core_course_get_courses_by_field",
            {"field": "ids", "value": ",".join(str(i) for i in ids)},
        )
        items = data.get("courses") if isinstance(data, dict) else None
        return [c for c in items if isinstance(c, dict)] if isinstance(items, list) else []

    async def action_events(
        self, timesortfrom: int, *, limitnum: int = 50, aftereventid: int | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"timesortfrom": timesortfrom, "limitnum": limitnum}
        if aftereventid:
            params["aftereventid"] = aftereventid
        data = await self.call("core_calendar_get_action_events_by_timesort", params)
        return data if isinstance(data, dict) else {}

    async def assignments(self, course_ids: list[int]) -> list[dict[str, Any]]:
        """Assignment definitions (dates, configs) flattened across courses."""
        data = await self.call("mod_assign_get_assignments", {"courseids": course_ids})
        out: list[dict[str, Any]] = []
        courses = data.get("courses") if isinstance(data, dict) else None
        for course in courses if isinstance(courses, list) else []:
            if isinstance(course, dict):
                for a in course.get("assignments") or []:
                    if isinstance(a, dict):
                        out.append({**a, "course": a.get("course", course.get("id"))})
        return out

    async def submission_status(self, assign_id: int) -> dict[str, Any]:
        data = await self.call("mod_assign_get_submission_status", {"assignid": assign_id})
        return data if isinstance(data, dict) else {}

    async def forums(self, course_ids: list[int]) -> list[dict[str, Any]]:
        data = await self.call("mod_forum_get_forums_by_courses", {"courseids": course_ids})
        return [f for f in data if isinstance(f, dict)] if isinstance(data, list) else []

    async def forum_discussions(self, forum_id: int, perpage: int = 5) -> list[dict[str, Any]]:
        data = await self.call(
            "mod_forum_get_forum_discussions",
            {"forumid": forum_id, "sortorder": -1, "page": 0, "perpage": perpage},
        )
        items = data.get("discussions") if isinstance(data, dict) else None
        return [d for d in items if isinstance(d, dict)] if isinstance(items, list) else []

    async def quizzes(self, course_ids: list[int]) -> list[dict[str, Any]]:
        data = await self.call("mod_quiz_get_quizzes_by_courses", {"courseids": course_ids})
        items = data.get("quizzes") if isinstance(data, dict) else None
        return [q for q in items if isinstance(q, dict)] if isinstance(items, list) else []

    async def grade_items(self, course_id: int, user_id: int) -> list[dict[str, Any]]:
        data = await self.call(
            "gradereport_user_get_grade_items", {"courseid": course_id, "userid": user_id}
        )
        grades = data.get("usergrades") if isinstance(data, dict) else None
        out: list[dict[str, Any]] = []
        for g in grades if isinstance(grades, list) else []:
            if isinstance(g, dict):
                out.extend(i for i in g.get("gradeitems") or [] if isinstance(i, dict))
        return out

    async def course_contents(self, course_id: int) -> list[dict[str, Any]]:
        data = await self.call("core_course_get_contents", {"courseid": course_id})
        return [s for s in data if isinstance(s, dict)] if isinstance(data, list) else []


def _check_payload(payload: Any) -> Any:
    """Map Moodle's in-band error objects to exceptions."""
    if isinstance(payload, dict) and ("exception" in payload or "errorcode" in payload):
        code = str(payload.get("errorcode") or payload.get("exception") or "unknown")
        if code in TOKEN_ERROR_CODES:
            raise LmsTokenError(code)
        raise LmsApiError(code, str(payload.get("message") or "")[:300])
    return payload
