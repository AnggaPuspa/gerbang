"""Shared fakes for LMS tests: Moodle mock transport and fixture loading."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs

import httpx

from app.lms.config import LmsConfig

FIXTURES = Path(__file__).parent / "fixtures" / "lms"
TOKEN = "tok-test-secret-0000"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def make_config(**overrides: Any) -> LmsConfig:
    base: dict[str, Any] = {"token": TOKEN, "db_path": ":memory:"}
    base.update(overrides)
    return LmsConfig(**base)


class FakeMoodle:
    """httpx transport serving fixtures by wsfunction. Records every request body."""

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses: dict[str, Any] = {
            "core_webservice_get_site_info": fixture("site_info"),
            "core_enrol_get_users_courses": fixture("courses"),
            "core_calendar_get_action_events_by_timesort": fixture("action_events"),
            "core_course_get_contents": [],
        }
        if responses:
            self.responses.update(responses)
        self.requests: list[dict[str, str]] = []
        self.urls: list[str] = []
        self.raw: list[httpx.Request] = []
        self.fail: Callable[[str], httpx.Response | Exception | None] | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(lambda request: self._handle(request))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.requests.append(body)
        self.urls.append(str(request.url))
        self.raw.append(request)
        function = body.get("wsfunction", "")
        if self.fail is not None:
            outcome = self.fail(function)
            if isinstance(outcome, Exception):
                raise outcome
            if outcome is not None:
                return outcome
        return httpx.Response(200, json=self.responses.get(function, []))

    def functions(self) -> list[str]:
        return [r["wsfunction"] for r in self.requests]


async def no_sleep(_seconds: float) -> None:
    return None
