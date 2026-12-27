"""Safe write access to the Drive mount.

Design rules (see README, "Tools tulis"):

* Every client path is split and validated here, then walked component by component
  with ``openat``-style calls (``dir_fd`` + ``O_NOFOLLOW``). There is no window between
  "check" and "use", so a symlink swapped in by another process cannot redirect a write
  outside the drive. Symlinks are refused anywhere in a write path.
* Files are written atomically: hidden temp file in the same directory (``O_EXCL``),
  ``fsync``, then ``link`` (no overwrite) or ``replace`` (explicit overwrite).
* Nothing is overwritten, replaced or removed unless the caller says so, and only a
  single file or an empty folder can be deleted.
* Protected paths (LMS snapshot folder, state database files, extra paths from the
  environment) are refused for every operation, and so are folders that contain them.
"""

from __future__ import annotations

import errno
import os
import re
import secrets
import stat
import threading
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.config import COURSES_BANK
from app.paths import Drive, DriveNotFound, DrivePathError, is_hidden_name

DEFAULT_PROTECTED_PATHS = (f"{COURSES_BANK}/_lms",)
DEFAULT_EXTENSIONS = (".md", ".txt")

# Internal database files (the bridge state DB and its SQLite sidecars), wherever they are.
_PROTECTED_NAME_RE = re.compile(r"\.(db|sqlite3?)(-wal|-shm|-journal)?$", re.IGNORECASE)

MAX_NAME_BYTES = 255
MAX_PATH_CHARS = 1024
MAX_DEPTH = 16
FILE_MODE = 0o664
DIR_MODE = 0o775
MAX_RENAME_ATTEMPTS = 1000
DEFAULT_UPLOAD_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".pdf", ".docx", ".xlsx", ".pptx",
    ".doc", ".xls", ".ppt", ".txt", ".md", ".csv",
)
TMP_PREFIX = ".drive-mcp-"

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS |= getattr(os, "O_CLOEXEC", 0)
_TMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
_TMP_FLAGS |= getattr(os, "O_CLOEXEC", 0)
_APPEND_FLAGS = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
_APPEND_FLAGS |= getattr(os, "O_CLOEXEC", 0)


class DriveWriteError(DrivePathError):
    """A write was refused. The message is safe to show to the client."""


class DriveProtectedError(DriveWriteError):
    """The path is protected (LMS snapshot, database files, configured paths)."""


class DriveSymlinkError(DriveWriteError):
    """A symlink was found where a real folder or file is required."""


class UploadConflict(DriveWriteError):
    """The target name is taken (``reject``) or no free numbered name was found."""

    def __init__(self, message: str, code: str = "conflict") -> None:
        super().__init__(message)
        self.code = code


def write_supported() -> bool:
    """Writes need dir_fd support (Linux/macOS). Windows is read-only."""
    return (
        os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and os.rename in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
        and hasattr(os, "O_NOFOLLOW")
    )


def normalize_extensions(items: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for item in items:
        ext = item.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if len(ext) < 2 or "/" in ext or "\\" in ext or any(c.isspace() for c in ext):
            raise ValueError(f"invalid file extension: {item!r}")
        out.append(ext)
    return tuple(dict.fromkeys(out))


def _protected_parts(path: str) -> tuple[str, ...]:
    parts = [p for p in path.strip().replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts:
        raise ValueError(f"protected path must not contain '..': {path!r}")
    return tuple(p.casefold() for p in parts)


@dataclass(slots=True)
class DriveWriter:
    drive: Drive
    max_bytes: int = 1024 * 1024
    max_file_bytes: int = 5 * 1024 * 1024
    extensions: tuple[str, ...] = DEFAULT_EXTENSIONS
    protected_paths: tuple[str, ...] = DEFAULT_PROTECTED_PATHS
    upload_max_bytes: int = 20 * 1024 * 1024
    upload_extensions: tuple[str, ...] = DEFAULT_UPLOAD_EXTENSIONS
    _protected: tuple[tuple[str, ...], ...] = field(init=False, default=())
    _lock: threading.Lock = field(init=False, default_factory=threading.Lock)

    def __post_init__(self) -> None:
        protected = {_protected_parts(p) for p in self.protected_paths}
        self._protected = tuple(sorted(p for p in protected if p))
        self.extensions = normalize_extensions(self.extensions)
        self.upload_extensions = normalize_extensions(self.upload_extensions)

    # -- validation ------------------------------------------------------------------

    @staticmethod
    def _check_name(name: str) -> None:
        if is_hidden_name(name):
            raise DriveWriteError(
                f"name not allowed: {name!r} (names starting with '.' and 'lost+found' are hidden)"
            )
        try:
            size = len(name.encode("utf-8"))
        except UnicodeEncodeError:
            raise DriveWriteError("name is not valid UTF-8 text") from None
        if size > MAX_NAME_BYTES:
            raise DriveWriteError(f"name too long (max {MAX_NAME_BYTES} bytes): {name[:40]!r}...")
        for ch in name:
            if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp"):
                raise DriveWriteError(f"name contains a control or invisible character: {name!r}")
        if name != name.strip():
            raise DriveWriteError(f"name must not start or end with a space: {name!r}")
        if name.endswith("."):
            raise DriveWriteError(f"name must not end with a dot: {name!r}")

    def _parts(self, user_path: Any, label: str = "path") -> list[str]:
        """Validated components of a client path. A leading '/' means the drive root."""
        if not isinstance(user_path, str):
            raise DriveWriteError(f"{label} must be a string")
        if "\x00" in user_path:
            raise DriveWriteError(f"{label} contains a NUL byte")
        parts: list[str] = []
        for part in user_path.strip().replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                raise DriveWriteError("path traversal ('..') is not allowed")
            self._check_name(part)
            parts.append(part)
        if len(parts) > MAX_DEPTH:
            raise DriveWriteError(f"{label} is too deep (max {MAX_DEPTH} levels)")
        if len("/".join(parts)) > MAX_PATH_CHARS:
            raise DriveWriteError(f"{label} is too long (max {MAX_PATH_CHARS} characters)")
        return parts

    def _need_parts(self, user_path: Any, label: str = "path") -> list[str]:
        parts = self._parts(user_path, label)
        if not parts:
            raise DriveWriteError(f"{label} must name a file or folder inside the drive, not the root")
        return parts

    def _check_protected(self, parts: list[str], *, include_parents: bool) -> None:
        """Refuse protected paths. With ``include_parents`` also folders that contain one."""
        rel = "/".join(parts)
        if parts and _PROTECTED_NAME_RE.search(parts[-1]):
            raise DriveProtectedError(f"protected path (internal database file): {rel}")
        key = tuple(p.casefold() for p in parts)
        for prot in self._protected:
            if key[: len(prot)] == prot:
                raise DriveProtectedError(f"protected path, cannot be modified through MCP: {rel}")
            if include_parents and prot[: len(key)] == key:
                raise DriveProtectedError(
                    f"protected path: {rel or '/'} contains a protected area "
                    f"('{'/'.join(prot)}') and cannot be moved or deleted"
                )

    def _check_extension(self, name: str) -> None:
        dot = name.rfind(".")
        ext = name[dot:].lower() if dot > 0 else ""
        if ext not in self.extensions:
            allowed = ", ".join(self.extensions)
            raise DriveWriteError(
                f"file type {ext or '(no extension)'!s} is not allowed for writing; allowed: {allowed}"
            )

    def _encode(self, content: Any, limit: int, label: str = "content") -> bytes:
        if not isinstance(content, str):
            raise DriveWriteError(f"{label} must be a string")
        if "\x00" in content:
            raise DriveWriteError(f"{label} contains a NUL byte; only text is accepted")
        try:
            data = content.encode("utf-8")
        except UnicodeEncodeError:
            raise DriveWriteError(f"{label} is not valid UTF-8 text") from None
        if len(data) > limit:
            raise DriveWriteError(
                f"{label} is too large: {len(data)} bytes, limit is {limit} bytes per write"
            )
        return data

    # -- low-level helpers -----------------------------------------------------------

    def _open_dir(self, parts: list[str], *, create: bool) -> int:
        """Open the folder ``parts`` below the root without ever following a symlink."""
        fd = os.open(self.drive.root, _DIR_FLAGS)
        try:
            for name in parts:
                created = False
                try:
                    nxt = os.open(name, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise DriveNotFound(f"folder not found: {'/'.join(parts)}") from None
                    try:
                        os.mkdir(name, DIR_MODE, dir_fd=fd)
                        created = True
                    except FileExistsError:
                        pass
                    nxt = self._open_child_dir(fd, name)
                except OSError as exc:
                    raise self._dir_error(exc, name, fd) from None
                if created:
                    os.fchmod(nxt, DIR_MODE)
                os.close(fd)
                fd = nxt
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _open_child_dir(self, fd: int, name: str) -> int:
        try:
            return os.open(name, _DIR_FLAGS, dir_fd=fd)
        except OSError as exc:
            raise self._dir_error(exc, name, fd) from None

    @classmethod
    def _dir_error(cls, exc: OSError, name: str, fd: int | None = None) -> Exception:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            is_link = False
            if fd is not None:
                st = cls._lstat(fd, name)
                is_link = st is not None and stat.S_ISLNK(st.st_mode)
            return (DriveSymlinkError if is_link else DriveWriteError)(
                f"'{name}' is a symlink or not a folder; symlinks and files cannot be used as folders"
            )
        if exc.errno == errno.ENOENT:
            return DriveNotFound(f"folder not found: {name}")
        return exc

    @staticmethod
    def _lstat(dirfd: int, name: str) -> os.stat_result | None:
        try:
            return os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    @staticmethod
    def _kind(st: os.stat_result) -> str:
        if stat.S_ISLNK(st.st_mode):
            return "symlink"
        if stat.S_ISDIR(st.st_mode):
            return "folder"
        if stat.S_ISREG(st.st_mode):
            return "file"
        return "special file"

    def _require_plain(self, st: os.stat_result, rel: str) -> None:
        if stat.S_ISLNK(st.st_mode):
            raise DriveWriteError(f"refusing to touch a symlink: {rel}")
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            raise DriveWriteError(f"refusing to touch a special file: {rel}")

    @staticmethod
    def _write_all(fd: int, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]

    @staticmethod
    def _sync_dir(dirfd: int) -> None:
        try:
            os.fsync(dirfd)
        except OSError:
            pass

    def _atomic_write(self, dirfd: int, name: str, data: bytes, mode: int, *, replace: bool) -> None:
        """Write ``data`` to ``name`` via a hidden temp file. Never leaves the temp file behind."""
        tmp = f"{TMP_PREFIX}{secrets.token_hex(8)}.tmp"
        fd = os.open(tmp, _TMP_FLAGS, 0o600, dir_fd=dirfd)
        try:
            try:
                self._write_all(fd, data)
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            if replace:
                os.replace(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
            else:
                try:
                    os.link(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
                except FileExistsError:
                    raise DriveWriteError(f"already exists: {name}") from None
                except OSError:
                    # Filesystem without hard links: fall back to check + rename.
                    if self._lstat(dirfd, name) is not None:
                        raise DriveWriteError(f"already exists: {name}") from None
                    os.replace(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
                else:
                    os.unlink(tmp, dir_fd=dirfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dirfd)
            except OSError:
                pass
            raise
        self._sync_dir(dirfd)

    # -- uploads ---------------------------------------------------------------------

    def begin_upload(self, parts: list[str]) -> UploadSession:
        """Open the destination folder (creating it) and a hidden temp file inside it."""
        return UploadSession(self, parts)

    # -- operations ------------------------------------------------------------------

    def write_file(self, path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
        parts = self._need_parts(path)
        rel = "/".join(parts)
        self._check_extension(parts[-1])
        self._check_protected(parts, include_parents=False)
        data = self._encode(content, self.max_bytes)
        with self._lock:
            dirfd = self._open_dir(parts[:-1], create=True)
            try:
                existing = self._lstat(dirfd, parts[-1])
                mode = FILE_MODE
                if existing is not None:
                    self._require_plain(existing, rel)
                    if not stat.S_ISREG(existing.st_mode):
                        raise DriveWriteError(f"path is a folder, not a file: {rel}")
                    if not overwrite:
                        raise DriveWriteError(
                            f"file already exists: {rel}. Set overwrite=true to replace it, "
                            "or use append_file to add text"
                        )
                    mode = stat.S_IMODE(existing.st_mode) or FILE_MODE
                self._atomic_write(dirfd, parts[-1], data, mode, replace=overwrite)
            finally:
                os.close(dirfd)
        return {
            "status": "overwritten" if existing is not None else "created",
            "path": rel,
            "size": len(data),
        }

    def append_file(
        self,
        path: str,
        content: str,
        create_if_missing: bool = False,
        ensure_newline: bool = True,
    ) -> dict[str, Any]:
        parts = self._need_parts(path)
        rel = "/".join(parts)
        self._check_extension(parts[-1])
        self._check_protected(parts, include_parents=False)
        data = self._encode(content, self.max_bytes)
        if not data:
            raise DriveWriteError("content must not be empty")
        with self._lock:
            dirfd = self._open_dir(parts[:-1], create=create_if_missing)
            try:
                existing = self._lstat(dirfd, parts[-1])
                if existing is None:
                    if not create_if_missing:
                        raise DriveNotFound(
                            f"file not found: {rel}. Use write_file to create it, "
                            "or set create_if_missing=true"
                        )
                    self._atomic_write(dirfd, parts[-1], data, FILE_MODE, replace=False)
                    return {"status": "created", "path": rel, "size": len(data), "appended_bytes": len(data)}
                self._require_plain(existing, rel)
                if not stat.S_ISREG(existing.st_mode):
                    raise DriveWriteError(f"path is a folder, not a file: {rel}")
                fd = os.open(parts[-1], _APPEND_FLAGS, dir_fd=dirfd)
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        raise DriveWriteError(f"not a regular file: {rel}")
                    prefix = b""
                    if ensure_newline and st.st_size > 0 and os.pread(fd, 1, st.st_size - 1) != b"\n":
                        prefix = b"\n"
                    total = st.st_size + len(prefix) + len(data)
                    if total > self.max_file_bytes:
                        raise DriveWriteError(
                            f"file would become {total} bytes, over the {self.max_file_bytes} byte "
                            f"limit per file: {rel}"
                        )
                    self._write_all(fd, prefix + data)
                    os.fsync(fd)
                finally:
                    os.close(fd)
            finally:
                os.close(dirfd)
        return {"status": "appended", "path": rel, "size": total, "appended_bytes": len(prefix) + len(data)}

    def create_folder(self, path: str) -> dict[str, Any]:
        parts = self._need_parts(path)
        rel = "/".join(parts)
        self._check_protected(parts, include_parents=False)
        with self._lock:
            dirfd = self._open_dir(parts[:-1], create=True)
            try:
                existing = self._lstat(dirfd, parts[-1])
                if existing is not None:
                    if stat.S_ISDIR(existing.st_mode):
                        return {"status": "exists", "path": rel, "type": "directory"}
                    raise DriveWriteError(f"a {self._kind(existing)} already exists at: {rel}")
                try:
                    os.mkdir(parts[-1], DIR_MODE, dir_fd=dirfd)
                except FileExistsError:
                    raise DriveWriteError(f"already exists: {rel}") from None
                os.chmod(parts[-1], DIR_MODE, dir_fd=dirfd)
                self._sync_dir(dirfd)
            finally:
                os.close(dirfd)
        return {"status": "created", "path": rel, "type": "directory"}

    def move(self, source: str, destination: str, overwrite: bool = False) -> dict[str, Any]:
        sp = self._need_parts(source, "source")
        dp = self._need_parts(destination, "destination")
        src, dst = "/".join(sp), "/".join(dp)
        self._check_protected(sp, include_parents=True)
        self._check_protected(dp, include_parents=False)
        if sp == dp:
            raise DriveWriteError("source and destination are the same path")
        if dp[: len(sp)] == sp:
            raise DriveWriteError("cannot move a folder into itself")
        with self._lock:
            sdir = self._open_dir(sp[:-1], create=False)
            try:
                sst = self._lstat(sdir, sp[-1])
                if sst is None:
                    raise DriveNotFound(f"source not found: {src}")
                self._require_plain(sst, src)
                is_dir = stat.S_ISDIR(sst.st_mode)
                ddir = self._open_dir(dp[:-1], create=True)
                try:
                    dst_st = self._lstat(ddir, dp[-1])
                    replaced = False
                    if dst_st is not None:
                        if not overwrite:
                            raise DriveWriteError(
                                f"destination already exists: {dst}. Set overwrite=true to replace "
                                "a file, or choose another name"
                            )
                        self._require_plain(dst_st, dst)
                        if is_dir or not stat.S_ISREG(dst_st.st_mode):
                            raise DriveWriteError(
                                "overwrite only replaces a file with a file; folders are never replaced"
                            )
                        replaced = True
                        os.replace(sp[-1], dp[-1], src_dir_fd=sdir, dst_dir_fd=ddir)
                    elif is_dir:
                        os.rename(sp[-1], dp[-1], src_dir_fd=sdir, dst_dir_fd=ddir)
                    else:
                        self._move_file_no_clobber(sdir, sp[-1], ddir, dp[-1], dst)
                    self._sync_dir(ddir)
                finally:
                    os.close(ddir)
            finally:
                os.close(sdir)
        out: dict[str, Any] = {
            "status": "moved",
            "path": dst,
            "from": src,
            "type": "directory" if is_dir else "file",
        }
        if not is_dir:
            out["size"] = sst.st_size
        if replaced:
            out["replaced_existing"] = True
        return out

    def _move_file_no_clobber(self, sdir: int, sname: str, ddir: int, dname: str, dst: str) -> None:
        try:
            os.link(sname, dname, src_dir_fd=sdir, dst_dir_fd=ddir, follow_symlinks=False)
        except FileExistsError:
            raise DriveWriteError(f"destination already exists: {dst}") from None
        except OSError:
            if self._lstat(ddir, dname) is not None:
                raise DriveWriteError(f"destination already exists: {dst}") from None
            os.rename(sname, dname, src_dir_fd=sdir, dst_dir_fd=ddir)
            return
        os.unlink(sname, dir_fd=sdir)

    def delete(self, path: str) -> dict[str, Any]:
        parts = self._need_parts(path)
        rel = "/".join(parts)
        self._check_protected(parts, include_parents=True)
        with self._lock:
            dirfd = self._open_dir(parts[:-1], create=False)
            try:
                st = self._lstat(dirfd, parts[-1])
                if st is None:
                    raise DriveNotFound(f"path not found: {rel}")
                self._require_plain(st, rel)
                if stat.S_ISDIR(st.st_mode):
                    try:
                        os.rmdir(parts[-1], dir_fd=dirfd)
                    except OSError as exc:
                        if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                            raise DriveWriteError(
                                f"folder is not empty: {rel}. Only empty folders can be deleted "
                                "(recursive delete is not supported; it may also contain hidden files)"
                            ) from None
                        raise
                else:
                    os.unlink(parts[-1], dir_fd=dirfd)
                self._sync_dir(dirfd)
            finally:
                os.close(dirfd)
        out: dict[str, Any] = {
            "status": "deleted",
            "path": rel,
            "type": "directory" if stat.S_ISDIR(st.st_mode) else "file",
        }
        if not stat.S_ISDIR(st.st_mode):
            out["size"] = st.st_size
        return out


def _numbered(name: str, n: int) -> str:
    """``foto.jpg`` -> ``foto-2.jpg``, keeping the whole name within MAX_NAME_BYTES."""
    dot = name.rfind(".")
    stem, ext = (name[:dot], name[dot:]) if dot > 0 else (name, "")
    suffix = f"-{n}"
    budget = MAX_NAME_BYTES - len(ext.encode("utf-8")) - len(suffix)
    stem = stem.encode("utf-8")[:budget].decode("utf-8", "ignore").rstrip(" .")
    return f"{stem}{suffix}{ext}"


class UploadSession:
    """One streamed upload: temp file in the destination folder, then a no-clobber commit.

    All methods are blocking; call them from a worker thread. The writer lock is held only
    while the folder is created and while the final name is claimed, never while the body
    is being received.
    """

    def __init__(self, writer: DriveWriter, parts: list[str]) -> None:
        self._w = writer
        self._parts = parts
        self._dirfd = -1
        self._fd = -1
        self._tmp = ""
        with writer._lock:
            self._dirfd = writer._open_dir(parts[:-1], create=True)
            try:
                tmp = f"{TMP_PREFIX}{secrets.token_hex(8)}.tmp"
                self._fd = os.open(tmp, _TMP_FLAGS, 0o600, dir_fd=self._dirfd)
                self._tmp = tmp
            except BaseException:
                os.close(self._dirfd)
                self._dirfd = -1
                raise

    def write(self, data: bytes) -> None:
        DriveWriter._write_all(self._fd, data)

    def abort(self) -> None:
        """Close descriptors and remove the temp file. Safe to call repeatedly."""
        if self._fd >= 0:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = -1
        if self._dirfd >= 0:
            if self._tmp:
                try:
                    os.unlink(self._tmp, dir_fd=self._dirfd)
                except OSError:
                    pass
                self._tmp = ""
            try:
                os.close(self._dirfd)
            except OSError:
                pass
            self._dirfd = -1

    def commit(self, on_conflict: str) -> tuple[str, str]:
        """Claim a final name. Returns ``(final_name, status)``; the temp file is gone after."""
        w, dirfd = self._w, self._dirfd
        os.fsync(self._fd)
        requested = self._parts[-1]
        try:
            with w._lock:
                if on_conflict == "overwrite":
                    name, status = self._claim_overwrite(requested)
                else:
                    name, status = self._claim_new(requested, on_conflict)
            self._tmp = ""
            w._sync_dir(dirfd)
            return name, status
        finally:
            os.close(self._fd)
            self._fd = -1
            self.abort()

    def _check_final(self, name: str) -> None:
        self._w._check_protected([*self._parts[:-1], name], include_parents=False)

    def _link(self, name: str) -> bool:
        """Hard-link the temp file to ``name`` without clobbering. False if the name is taken."""
        dirfd, tmp = self._dirfd, self._tmp
        os.fchmod(self._fd, FILE_MODE)
        try:
            os.link(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
        except FileExistsError:
            return False
        except OSError:
            # Filesystem without hard links: fall back to check + rename (lock is held).
            if DriveWriter._lstat(dirfd, name) is not None:
                return False
            os.replace(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
            self._tmp = ""
            return True
        os.unlink(tmp, dir_fd=dirfd)
        self._tmp = ""
        return True

    def _claim_new(self, requested: str, on_conflict: str) -> tuple[str, str]:
        if on_conflict == "reject":
            self._check_final(requested)
            if self._link(requested):
                return requested, "created"
            raise UploadConflict(f"already exists: {'/'.join(self._parts)}")
        for n in range(1, MAX_RENAME_ATTEMPTS + 1):
            name = requested if n == 1 else _numbered(requested, n)
            self._check_final(name)
            if self._link(name):
                return name, "created" if n == 1 else "renamed"
        raise UploadConflict(
            f"no free name found after {MAX_RENAME_ATTEMPTS} attempts", "conflict_exhausted"
        )

    def _claim_overwrite(self, name: str) -> tuple[str, str]:
        self._check_final(name)
        dirfd = self._dirfd
        for _ in range(3):
            existing = DriveWriter._lstat(dirfd, name)
            if existing is None:
                if self._link(name):
                    return name, "created"
                continue
            rel = "/".join(self._parts)
            if stat.S_ISLNK(existing.st_mode):
                raise DriveSymlinkError(f"refusing to overwrite a symlink: {rel}")
            if not stat.S_ISREG(existing.st_mode):
                raise DriveWriteError(f"cannot overwrite, not a regular file: {rel}")
            os.fchmod(self._fd, stat.S_IMODE(existing.st_mode) or FILE_MODE)
            os.replace(self._tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
            self._tmp = ""
            return name, "overwritten"
        raise UploadConflict("target changed while uploading, try again", "conflict_exhausted")
