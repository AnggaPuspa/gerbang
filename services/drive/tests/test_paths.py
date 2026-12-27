from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.paths import Drive, DriveNotFound, DrivePathError


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        ("/", ""),
        ("notes", "notes"),
        ("/notes/", "notes"),
        ("./notes//sub/./deep.txt", "notes/sub/deep.txt"),
        ("notes\\sub\\deep.txt", "notes/sub/deep.txt"),
        (None, ""),
    ],
)
def test_normalize(raw: str | None, expected: str) -> None:
    assert Drive.normalize(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "..",
        "../etc/passwd",
        "notes/../../etc/passwd",
        "notes/../dokumen",  # even when it would stay inside the root
        "/../../etc/shadow",
        "..\\..\\windows\\win.ini",
    ],
)
def test_traversal_is_rejected(drive: Drive, raw: str) -> None:
    with pytest.raises(DrivePathError, match="traversal"):
        drive.resolve(raw)


def test_nul_byte_is_rejected(drive: Drive) -> None:
    with pytest.raises(DrivePathError):
        drive.resolve("notes/kuliah.md\x00.txt")


def test_absolute_path_is_relative_to_drive_root(drive: Drive) -> None:
    rel, real = drive.resolve("/notes/kuliah.md")
    assert rel == "notes/kuliah.md"
    assert real == drive.root / "notes" / "kuliah.md"
    with pytest.raises(DriveNotFound):
        drive.resolve("/etc/passwd")


@pytest.mark.parametrize(
    "raw",
    [".secret.txt", "lost+found", "lost+found/orphan.txt", "notes/.obsidian/config.json"],
)
def test_hidden_paths_look_like_missing_paths(drive: Drive, raw: str) -> None:
    with pytest.raises(DriveNotFound):
        drive.resolve(raw)


def test_missing_path(drive: Drive) -> None:
    with pytest.raises(DriveNotFound):
        drive.resolve("notes/nope.md")


def test_dokumen_is_readable(drive: Drive) -> None:
    rel, real = drive.resolve("dokumen/surat.txt")
    assert rel == "dokumen/surat.txt"
    assert real.is_file()


def test_listing_hides_dotfiles_and_lost_found(drive: Drive) -> None:
    names = [e.name for e in drive.list_dir("", drive.root)]
    assert names == ["courses", "dokumen", "notes", "projects", "config.yaml"]
    walked = {e.rel for e in drive.walk("", drive.root)}
    assert "notes/kuliah.md" in walked
    assert not any(".obsidian" in rel or "lost+found" in rel or ".secret" in rel for rel in walked)


def _symlink_or_skip(target: Path, link: Path, is_dir: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except (OSError, NotImplementedError):
        pytest.skip("creating symlinks is not permitted on this system")


def test_symlink_escaping_root_is_blocked(tmp_path: Path, drive: Drive) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "passwd").write_text("root:x:0:0", encoding="utf-8")
    _symlink_or_skip(outside, drive.root / "notes" / "escape", is_dir=True)
    with pytest.raises(DrivePathError, match="escapes"):
        drive.resolve("notes/escape/passwd")
    listed = [e.name for e in drive.list_dir("notes", drive.root / "notes")]
    assert "escape" not in listed


def test_symlink_to_hidden_file_is_hidden(drive: Drive) -> None:
    _symlink_or_skip(drive.root / ".secret.txt", drive.root / "notes" / "alias.txt")
    with pytest.raises(DriveNotFound):
        drive.resolve("notes/alias.txt")


def test_looks_mounted(tmp_path: Path, drive: Drive) -> None:
    assert drive.looks_mounted()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert not Drive(empty).looks_mounted()
    assert not Drive(tmp_path / "missing").looks_mounted()
