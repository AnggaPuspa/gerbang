"""Read-only access to the mounted Drive, used only to send files to Telegram.

Listing, searching and writing Drive files is done by the Gerbang Drive MCP server.
This module never writes, never follows a symlink and never logs paths.
"""
from __future__ import annotations

import fnmatch
import os
import stat as stat_mod
from typing import BinaryIO

from app.drive import copy as C
from app.lms.parse import normalize
from app.security import UnsafePathError, open_nofollow, safe_path

MAX_CLOSE = 5
MAX_REL = 400

_DENY_PATTERNS = (
    "*.db", "*.sqlite*", "*.env", ".env*", "*.pem", "*.key", "id_rsa*", "*.p12",
    "*secret*", "*credential*", "*.bak", "*.tmp",
)
_DENY_FOLDERS = frozenset({"state", ".git"})
_BIN = getattr(os, "O_BINARY", 0)


class DriveError(Exception):
    """Refusal with a short Indonesian message that is safe to show."""

    def __init__(self, message: str, code: str = "error", **info: object) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.info = info


def clean_rel(rel: str) -> str:
    """Strip the container mount prefix and surrounding whitespace."""
    if not isinstance(rel, str):
        raise DriveError(C.PATH_INVALID, "invalid")
    text = rel.strip().replace("\x00", "")
    for prefix in ("/data/drive/", "/drive/", "drive/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.strip("/")
    if not text or len(text) > MAX_REL:
        raise DriveError(C.PATH_INVALID, "invalid")
    return text


def _denied(rel: str) -> bool:
    parts = rel.split("/")
    if any(p.lower() in _DENY_FOLDERS for p in parts[:-1]):
        return True
    name = parts[-1].lower()
    return any(fnmatch.fnmatch(name, pat) for pat in _DENY_PATTERNS)


class DriveReader:
    def __init__(self, root: str, *, send_max_bytes: int, scan_max: int = 20_000) -> None:
        self._root = root
        self._send_max = send_max_bytes
        self._scan_max = scan_max

    @property
    def enabled(self) -> bool:
        return bool(self._root) and os.path.isdir(self._root)

    def resolve(self, rel: str) -> tuple[str, str]:
        """Return (clean relative path, absolute path). Raises DriveError."""
        if not self.enabled:
            raise DriveError(C.DRIVE_OFF, "off")
        rel = clean_rel(rel)
        try:
            absolute = safe_path(self._root, rel)
        except UnsafePathError:
            raise DriveError(C.PATH_INVALID, "invalid") from None
        if _denied(rel):
            raise DriveError(C.PROTECTED_AREA, "protected")
        return rel, absolute

    def open_for_send(self, rel: str) -> tuple[BinaryIO, str, int, str]:
        """Open a regular file read-only. Returns (file, filename, size, clean rel)."""
        rel, absolute = self.resolve(rel)
        try:
            fd = open_nofollow(absolute, os.O_RDONLY | _BIN)
        except FileNotFoundError:
            raise DriveError(C.NOT_FOUND.format(path=rel), "not_found") from None
        except OSError:
            raise DriveError(C.PATH_INVALID, "invalid") from None
        try:
            st = os.fstat(fd)
            if not stat_mod.S_ISREG(st.st_mode):
                raise DriveError(C.NOT_A_FILE.format(path=rel), "not_file")
            if st.st_size > self._send_max:
                raise DriveError(
                    C.TOO_LARGE_SEND.format(
                        path=rel, size=_human(st.st_size), limit=_human(self._send_max),
                        where=rel,
                    ),
                    "too_large",
                )
            fh = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        return fh, os.path.basename(absolute), st.st_size, rel

    def close_matches(self, rel: str) -> list[str]:
        """Relative paths of files whose name resembles the missing one."""
        if not self.enabled:
            return []
        try:
            words = normalize(os.path.splitext(clean_rel(rel).split("/")[-1])[0]).split()
        except DriveError:
            return []
        if not words:
            return []
        found: list[str] = []
        seen = 0
        stack = [""]
        while stack and len(found) < MAX_CLOSE and seen < self._scan_max:
            cur = stack.pop()
            try:
                it = list(os.scandir(os.path.join(self._root, cur)))
            except OSError:
                continue
            for entry in sorted(it, key=lambda e: e.name):
                seen += 1
                if seen > self._scan_max:
                    break
                sub = f"{cur}/{entry.name}" if cur else entry.name
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name.lower() not in _DENY_FOLDERS:
                            stack.append(sub)
                    elif entry.is_file(follow_symlinks=False) and not _denied(sub):
                        norm = normalize(entry.name)
                        if all(w in norm for w in words):
                            found.append(sub)
                            if len(found) >= MAX_CLOSE:
                                break
                except OSError:
                    continue
        return found


def _human(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"
