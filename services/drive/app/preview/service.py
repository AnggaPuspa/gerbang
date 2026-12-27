"""Glue shared by the MCP tool and the HTTP routes."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.paths import Drive, DriveNotFound, iso_time
from app.preview.files import (
    PreviewForbidden,
    PreviewPolicy,
    open_for_preview,
)
from app.preview.tokens import TokenSigner

audit = logging.getLogger("bridge.audit")


def log_path(path: str) -> str:
    return repr(path[:200])


@dataclass(slots=True)
class PreviewService:
    drive: Drive
    signer: TokenSigner
    policy: PreviewPolicy
    base_url: str
    ttl_seconds: int
    clock: Callable[[], float] = time.time

    def create_link(self, path: str) -> dict[str, Any]:
        """Validate ``path`` and return a signed link. Raises the errors of ``open_for_preview``."""
        rel, real = self.drive.resolve(path)  # missing, hidden or escaping paths fail here
        if real.is_dir():
            raise PreviewForbidden("The path is a directory, not a file.")
        opened = open_for_preview(self.policy, rel)
        try:
            token, expiry = self.signer.sign(opened.rel, self.ttl_seconds, self.clock())
            info = {
                "ok": True,
                "url": f"{self.base_url}/p/{token}",
                "type": opened.category,
                "filename": opened.name,
                "size": opened.size,
                "extension": opened.ext,
                "expires_at": iso_time(expiry),
                "expires_in_seconds": self.ttl_seconds,
            }
        finally:
            opened.close()
        audit.info(
            "preview_link status=created path=%s type=%s size=%d ttl=%d",
            log_path(opened.rel), opened.category, opened.size, self.ttl_seconds,
        )
        return info


__all__ = ["DriveNotFound", "PreviewService", "log_path"]
