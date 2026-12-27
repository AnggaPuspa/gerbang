"""Safe, read-only access to the Drive mount.

Every path that comes from a client goes through :meth:`Drive.resolve`, which
normalizes it, rejects traversal, hides dotfiles and ``lost+found``, and checks
that the real path (after symlinks) is still inside the drive root.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HIDDEN_NAMES = frozenset({"lost+found"})


class DrivePathError(ValueError):
    """The requested path is invalid or escapes the drive root."""


class DriveNotFound(DrivePathError):
    """The path does not exist or is hidden. Callers cannot tell the two apart."""


def is_hidden_name(name: str) -> bool:
    return name.startswith(".") or name in HIDDEN_NAMES


def is_visible_rel(rel: str) -> bool:
    """True when no component of a normalized relative path is hidden."""
    return not rel or all(part and not is_hidden_name(part) for part in rel.split("/"))


def is_under(rel: str, parent: str) -> bool:
    """True when ``rel`` equals ``parent`` or lies below it (both normalized)."""
    return parent == "" or rel == parent or rel.startswith(parent + "/")


def iso_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class Entry:
    rel: str
    name: str
    is_dir: bool
    size: int
    mtime_ns: int
    is_link: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "path": self.rel,
            "name": self.name,
            "type": "directory" if self.is_dir else "file",
            "modified": iso_time(self.mtime_ns / 1e9),
        }
        if not self.is_dir:
            data["size"] = self.size
        return data


class Drive:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(os.path.realpath(root))
        self._root_norm = os.path.normcase(str(self.root))
        self._root_prefix = self._root_norm.rstrip(os.sep) + os.sep

    # -- path handling -------------------------------------------------------------

    @staticmethod
    def normalize(user_path: str | None) -> str:
        """Turn a client path into a normalized relative POSIX path ('' = drive root).

        A leading '/' is accepted and means the drive root, so '/notes' and
        'notes' are the same path.
        """
        if user_path is None:
            return ""
        if not isinstance(user_path, str):
            raise DrivePathError("path must be a string")
        if "\x00" in user_path:
            raise DrivePathError("path contains a NUL byte")
        parts: list[str] = []
        for part in user_path.strip().replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                raise DrivePathError("path traversal ('..') is not allowed")
            if is_hidden_name(part):
                raise DriveNotFound("path not found")
            parts.append(part)
        return "/".join(parts)

    def within_root(self, real_path: str | os.PathLike[str]) -> bool:
        real_norm = os.path.normcase(os.fspath(real_path))
        return real_norm == self._root_norm or real_norm.startswith(self._root_prefix)

    def _real_rel(self, real_path: str) -> str | None:
        """Relative POSIX path of a real path inside the root, or None if outside."""
        if not self.within_root(real_path):
            return None
        rel = os.path.relpath(real_path, self.root)
        return "" if rel == "." else rel.replace(os.sep, "/")

    def abs_path(self, rel: str) -> Path:
        """Absolute path for an already-normalized relative path (no checks)."""
        return self.root.joinpath(*rel.split("/")) if rel else self.root

    def resolve(self, user_path: str | None) -> tuple[str, Path]:
        """Validate a client path and return (normalized rel path, real absolute path)."""
        rel = self.normalize(user_path)
        real = os.path.realpath(self.abs_path(rel))
        real_rel = self._real_rel(real)
        if real_rel is None:
            raise DrivePathError("path escapes the drive root")
        if not is_visible_rel(real_rel):
            raise DriveNotFound(f"path not found: {rel}")
        if not os.path.exists(real):
            raise DriveNotFound(f"path not found: {rel}")
        return rel, Path(real)

    # -- listing -------------------------------------------------------------------

    def entry(self, rel: str, path: Path) -> Entry:
        st = path.stat()
        is_dir = stat.S_ISDIR(st.st_mode)
        name = rel.rsplit("/", 1)[-1] if rel else ""
        return Entry(rel, name, is_dir, 0 if is_dir else st.st_size, st.st_mtime_ns)

    def _child(self, parent_rel: str, de: os.DirEntry[str]) -> Entry | None:
        if is_hidden_name(de.name):
            return None
        try:
            is_link = de.is_symlink()
            if is_link:
                real_rel = self._real_rel(os.path.realpath(de.path))
                if real_rel is None or not is_visible_rel(real_rel):
                    return None
            st = de.stat()  # follows symlinks
        except OSError:
            return None
        is_dir = stat.S_ISDIR(st.st_mode)
        if not is_dir and not stat.S_ISREG(st.st_mode):
            return None  # sockets, FIFOs, devices
        rel = f"{parent_rel}/{de.name}" if parent_rel else de.name
        return Entry(rel, de.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime_ns, is_link)

    def list_dir(self, rel: str, path: Path) -> list[Entry]:
        """Visible children of a directory: folders first, then files, by name."""
        children: list[Entry] = []
        with os.scandir(path) as it:
            for de in it:
                child = self._child(rel, de)
                if child is not None:
                    children.append(child)
        children.sort(key=lambda e: (not e.is_dir, e.name.casefold()))
        return children

    def walk(
        self, rel: str, path: Path, descend: Callable[[str], bool] | None = None
    ) -> Iterator[Entry]:
        """Depth-first walk of visible entries below ``path``.

        Symlinked folders are listed but never descended into, which rules out loops.
        ``descend(rel)`` can veto entering a folder (it is still yielded).
        """
        stack: list[tuple[str, Path]] = [(rel, path)]
        while stack:
            cur_rel, cur_path = stack.pop()
            try:
                children = self.list_dir(cur_rel, cur_path)
            except OSError:
                continue
            subdirs: list[tuple[str, Path]] = []
            for child in children:
                yield child
                if child.is_dir and not child.is_link and (descend is None or descend(child.rel)):
                    subdirs.append((child.rel, cur_path / child.name))
            stack.extend(reversed(subdirs))

    def walk_files(
        self, rel: str, path: Path, descend: Callable[[str], bool] | None = None
    ) -> Iterator[Entry]:
        return (e for e in self.walk(rel, path, descend) if not e.is_dir)

    def looks_mounted(self) -> bool:
        """False when the root is missing or has no visible entries (e.g. a failed mount)."""
        try:
            return any(self.list_dir("", self.root))
        except OSError:
            return False
