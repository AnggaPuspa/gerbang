"""In-process fake of the Hindsight HTTP API, served through httpx.MockTransport."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

import httpx

API_KEY = "tenant-key-for-tests"
BASE_URL = "http://hindsight.test:8888"


@dataclass
class MockHindsight:
    api_key: str = API_KEY
    requests: list[httpx.Request] = field(default_factory=list)
    documents: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    # Responses to force, in order, before normal handling resumes:
    # an int status, a (status, headers) tuple, or an Exception to raise.
    script: list[Any] = field(default_factory=list)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    @property
    def retains(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST"]

    @property
    def deletes(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "DELETE"]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.script:
            forced = self.script.pop(0)
            if isinstance(forced, Exception):
                raise forced
            status, headers = forced if isinstance(forced, tuple) else (forced, {})
            return httpx.Response(status, headers=headers, json={"detail": f"forced {status}"})
        if request.headers.get("authorization") != f"Bearer {self.api_key}":
            return httpx.Response(401, json={"detail": "unauthorized"})

        segments = request.url.raw_path.decode().split("?")[0].strip("/").split("/")
        # v1 / default / banks / {bank_id} / (memories | documents/{document_id})
        if segments[:3] != ["v1", "default", "banks"] or len(segments) < 5:
            return httpx.Response(404, json={"detail": "Not Found"})
        bank = unquote(segments[3])
        if request.method == "POST" and segments[4:] == ["memories"]:
            body = json.loads(request.content)
            for item in body["items"]:
                self.documents[(bank, item["document_id"])] = item
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "bank_id": bank,
                    "items_count": len(body["items"]),
                    "async": body.get("async", False),
                    "operation_id": f"op-{len(self.requests)}",
                },
            )
        if request.method == "DELETE" and segments[4] == "documents" and len(segments) == 6:
            document_id = unquote(segments[5])
            if self.documents.pop((bank, document_id), None) is None:
                return httpx.Response(404, json={"detail": "Document not found"})
            return httpx.Response(200, json={"success": True, "document_id": document_id})
        return httpx.Response(405, json={"detail": "Method Not Allowed"})
