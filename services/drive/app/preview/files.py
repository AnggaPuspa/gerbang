"""What may be previewed, and safe no-follow access to it.

This module is the single source of truth for the extension allow-list, the category of
each type and the fixed Content-Type map (``mimetypes`` is deliberately not used, so the
answer never depends on the host's mime database).
"""

from __future__ import annotations

import errno
import os
import stat
from dataclasses import dataclass

from app.paths import Drive, DriveNotFound, DrivePathError
from app.writer import _PROTECTED_NAME_RE, DEFAULT_PROTECTED_PATHS, _protected_parts

CATEGORY_BY_EXT: dict[str, str] = {
    ".pdf": "pdf",
    ".md": "markdown",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".gif": "image",
    ".svg": "image",
    ".txt": "text",
    ".json": "text",
    ".yaml": "text",
    ".yml": "text",
    ".py": "text",
    ".ts": "text",
    ".js": "text",
    ".sql": "text",
    ".log": "text",
    ".csv": "csv",
    ".docx": "docx",
    ".xlsx": "xlsx",
}
SUPPORTED_EXTENSIONS: tuple[str, ...] = tuple(CATEGORY_BY_EXT)
# Categories whose whole content is loaded into the viewer page (smaller cap).
TEXT_CATEGORIES = frozenset({"text", "csv", "markdown"})

# Source files are served as text/plain so a browser never runs or renders them.
CONTENT_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".md": "text/markdown; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".yaml": "text/plain; charset=utf-8",
    ".yml": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".ts": "text/plain; charset=utf-8",
    ".js": "text/plain; charset=utf-8",
    ".sql": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

_FILE_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)  # a FIFO must not block open(); fstat rejects it after
    | getattr(os, "O_CLOEXEC", 0)
)
_DIR_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def preview_supported() -> bool:
    return os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")


class PreviewError(Exception):
    """Base class; ``str(exc)`` is a clear English message safe for the MCP tool."""


class PreviewForbidden(PreviewError):
    """Valid request for a file that must not be previewed (type, protected, symlink...)."""


class PreviewNotFound(PreviewError):
    pass


class PreviewTooLarge(PreviewError):
    pass


def extension_of(name: str) -> str:
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


@dataclass(frozen=True, slots=True)
class PreviewPolicy:
    drive: Drive
    max_bytes: int
    text_max_bytes: int
    protected_paths: tuple[str, ...] = DEFAULT_PROTECTED_PATHS

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "protected_paths", tuple(p for p in map(_protected_parts, self.protected_paths) if p)
        )

    def limit_for(self, category: str) -> int:
        if category in TEXT_CATEGORIES:
            return min(self.max_bytes, self.text_max_bytes)
        return self.max_bytes


@dataclass(frozen=True, slots=True)
class OpenedFile:
    """An open read-only descriptor. The caller must ``close()`` it."""

    fd: int
    rel: str
    name: str
    ext: str
    category: str
    size: int
    mtime_ns: int
    ino: int

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.ext]

    @property
    def etag(self) -> str:
        return f'"{self.ino:x}-{self.size:x}-{self.mtime_ns:x}"'


def _check_allowed(policy: PreviewPolicy, parts: list[str]) -> tuple[str, str]:
    name = parts[-1]
    ext = extension_of(name)
    category = CATEGORY_BY_EXT.get(ext)
    if category is None:
        raise PreviewForbidden(
            f"File type {ext or '(no extension)'} cannot be previewed. "
            f"Supported: {', '.join(SUPPORTED_EXTENSIONS)}"
        )
    if _PROTECTED_NAME_RE.search(name):
        raise PreviewForbidden("Internal database files cannot be previewed.")
    key = tuple(p.casefold() for p in parts)
    for prot in policy.protected_paths:
        if key[: len(prot)] == prot:
            raise PreviewForbidden("This path is protected and cannot be previewed.")
    return ext, category


def open_for_preview(policy: PreviewPolicy, path: str) -> OpenedFile:
    """Validate ``path`` again and open it without ever following a symlink.

    Called for every request, so a file swapped for a symlink (or removed, or grown past
    the limit) after a link was issued is caught here.
    """
    rel = Drive.normalize(path)  # DrivePathError / DriveNotFound for '..', NUL, hidden names
    if not rel:
        raise PreviewForbidden("The drive root is not a file.")
    parts = rel.split("/")
    ext, category = _check_allowed(policy, parts)
    dir_fd = os.open(policy.drive.root, _DIR_FLAGS)
    try:
        for name in parts[:-1]:
            try:
                nxt = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
            except OSError as exc:
                raise _open_error(exc, name, dir_fd) from None
            os.close(dir_fd)
            dir_fd = nxt
        try:
            fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=dir_fd)
        except OSError as exc:
            raise _open_error(exc, parts[-1], dir_fd) from None
    finally:
        os.close(dir_fd)
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            raise PreviewForbidden("The path is a directory, not a file.")
        if not stat.S_ISREG(st.st_mode):
            raise PreviewForbidden("Only regular files can be previewed.")
        limit = policy.limit_for(category)
        if st.st_size > limit:
            raise PreviewTooLarge(
                f"File is too large for preview ({st.st_size} bytes, limit {limit} bytes)."
            )
        return OpenedFile(
            fd, rel, parts[-1], ext, category, st.st_size, st.st_mtime_ns, st.st_ino
        )
    except BaseException:
        os.close(fd)
        raise


def _open_error(exc: OSError, name: str, dir_fd: int) -> Exception:
    is_link = exc.errno == errno.ELOOP
    if exc.errno == errno.ENOTDIR:  # O_DIRECTORY|O_NOFOLLOW reports a symlink this way
        try:
            is_link = stat.S_ISLNK(os.lstat(name, dir_fd=dir_fd).st_mode)
        except OSError:
            pass
    if is_link:
        return PreviewForbidden("Symbolic links cannot be previewed.")
    if exc.errno in (errno.ENOENT, errno.ENOTDIR):
        return PreviewNotFound("File not found.")
    if exc.errno in (errno.EACCES, errno.EPERM):
        return PreviewForbidden("Permission denied.")
    return PreviewNotFound("File not found.")


__all__ = [
    "CATEGORY_BY_EXT",
    "CONTENT_TYPES",
    "DriveNotFound",
    "DrivePathError",
    "OpenedFile",
    "PreviewError",
    "PreviewForbidden",
    "PreviewNotFound",
    "PreviewPolicy",
    "PreviewTooLarge",
    "SUPPORTED_EXTENSIONS",
    "extension_of",
    "open_for_preview",
    "preview_supported",
]
