"""Allowlist gate and path safety."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Awaitable, Callable

from telegram import Update
from telegram.ext import Application, ApplicationHandlerStop, ContextTypes, TypeHandler

__all__ = [
    "UnsafePathError",
    "safe_path",
    "open_nofollow",
    "make_gate",
    "register_gate",
    "GATE_GROUP",
]

GATE_GROUP = -1


def make_gate(
    allowed_user_id: int,
) -> Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]:
    """Build the allowlist gate callback for ``allowed_user_id``.

    Updates without an ``effective_user``, or from any other user, are dropped
    silently (no reply, no logging of content) by raising ``ApplicationHandlerStop``.
    """

    async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if user is None or user.id != allowed_user_id:
            raise ApplicationHandlerStop

    return gate


def register_gate(application: Application, allowed_user_id: int) -> None:
    """Register the allowlist gate as a ``TypeHandler(Update, gate)`` in group -1."""
    application.add_handler(TypeHandler(Update, make_gate(allowed_user_id)), group=GATE_GROUP)


class UnsafePathError(ValueError):
    """Raised when a relative path would escape or traverse a symlink."""


def safe_path(root: str | os.PathLike[str], rel: str) -> str:
    """Resolve ``rel`` under ``root`` and return the absolute candidate path.

    Rejects absolute paths, drive letters, ``..`` components, NUL bytes and
    backslashes; verifies containment against ``realpath(root)``; and rejects
    a symlink on every existing component below the root. The target itself
    need not exist.
    """
    if not isinstance(rel, str) or not rel:
        raise UnsafePathError("empty path")
    if "\x00" in rel:
        raise UnsafePathError("NUL byte in path")
    if "\\" in rel:
        raise UnsafePathError("backslash in path")
    if (
        rel.startswith("/")
        or os.path.isabs(rel)
        or os.path.splitdrive(rel)[0]
        or re.match(r"^[A-Za-z]:", rel)
    ):
        raise UnsafePathError("absolute path")
    if any(part == ".." for part in rel.split("/")):
        raise UnsafePathError("parent traversal")

    root_real = os.path.realpath(os.fspath(root))
    candidate = os.path.normpath(os.path.join(root_real, rel))

    try:
        inside = os.path.commonpath([root_real, candidate]) == root_real
    except ValueError:
        inside = False
    if not inside or candidate == root_real:
        raise UnsafePathError("path escapes root")

    # Walk each existing component below the root; reject any symlink.
    current = root_real
    for part in os.path.relpath(candidate, root_real).split(os.sep):
        current = os.path.join(current, part)
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break  # remaining components do not exist yet
        except OSError as exc:
            raise UnsafePathError(f"cannot stat path component: {exc.strerror}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise UnsafePathError("symlink in path")

    # Final check: the fully resolved path must still be contained.
    resolved = os.path.realpath(candidate)
    try:
        if os.path.commonpath([root_real, resolved]) != root_real:
            raise UnsafePathError("path escapes root")
    except ValueError as exc:
        raise UnsafePathError("path escapes root") from exc
    return candidate


def open_nofollow(path: str, flags: int, mode: int = 0o644) -> int:
    """``os.open`` that refuses to follow a symlink on the final component."""
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    return os.open(path, flags, mode)
