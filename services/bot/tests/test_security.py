"""Unit tests for the allowlist gate and path safety (Requirements 2.3, 3.5)."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest
from telegram.ext import Application, ApplicationHandlerStop, TypeHandler

from app.security import GATE_GROUP, UnsafePathError, make_gate, register_gate, safe_path

ALLOWED = 12345


class _FakeMessage:
    def __init__(self) -> None:
        self.replies: list[str] = []

    async def reply_text(self, text: str, **kwargs) -> None:  # pragma: no cover
        self.replies.append(text)


def _update(user_id: int | None):
    message = _FakeMessage()
    user = None if user_id is None else SimpleNamespace(id=user_id)
    return SimpleNamespace(effective_user=user, effective_message=message), message


# --- gate -------------------------------------------------------------------


@pytest.mark.parametrize("user_id", [1, 0, -1, ALLOWED + 1, 99999999999])
def test_gate_stops_other_users_without_reply(user_id):
    gate = make_gate(ALLOWED)
    update, message = _update(user_id)
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(gate(update, None))
    assert message.replies == []


def test_gate_stops_update_without_user():
    gate = make_gate(ALLOWED)
    update, message = _update(None)
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(gate(update, None))
    assert message.replies == []


def test_gate_passes_allowed_user():
    gate = make_gate(ALLOWED)
    update, message = _update(ALLOWED)
    assert asyncio.run(gate(update, None)) is None
    assert message.replies == []


def test_register_gate_uses_group_minus_one_type_handler():
    app = Application.builder().token("123456:TESTTOKEN").build()
    register_gate(app, ALLOWED)
    assert GATE_GROUP == -1
    handlers = app.handlers[GATE_GROUP]
    assert len(handlers) == 1
    assert isinstance(handlers[0], TypeHandler)


# --- safe_path --------------------------------------------------------------


def test_safe_path_accepts_nested_nonexistent_target(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    result = safe_path(root, "2025/2025-01-01-1200-tg1.md")
    assert result == os.path.join(os.path.realpath(root), "2025", "2025-01-01-1200-tg1.md")


@pytest.mark.parametrize(
    "rel",
    [
        "",
        "../x.md",
        "a/../../x.md",
        "a/..",
        "..",
        "/etc/passwd",
        "C:/Windows/x.md",
        "C:x.md",
        "a\x00b.md",
        "a\\b.md",
        "..\\x.md",
        ".",
    ],
)
def test_safe_path_rejects_unsafe_input(tmp_path, rel):
    root = tmp_path / "notes"
    root.mkdir()
    with pytest.raises(UnsafePathError):
        safe_path(root, rel)


def test_safe_path_rejects_absolute_path_inside_root(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    with pytest.raises(UnsafePathError):
        safe_path(root, str(root / "x.md"))


def _symlink_or_skip(target, link, is_dir: bool) -> None:
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symlink creation not permitted on this platform")


def test_safe_path_rejects_symlinked_directory(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    _symlink_or_skip(outside, root / "2025", True)
    with pytest.raises(UnsafePathError):
        safe_path(root, "2025/x.md")


def test_safe_path_rejects_symlinked_file(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    _symlink_or_skip(secret, root / "x.md", False)
    with pytest.raises(UnsafePathError):
        safe_path(root, "x.md")


def test_safe_path_rejects_symlink_to_inside_root(tmp_path):
    root = tmp_path / "notes"
    (root / "real").mkdir(parents=True)
    _symlink_or_skip(root / "real", root / "alias", True)
    with pytest.raises(UnsafePathError):
        safe_path(root, "alias/x.md")
