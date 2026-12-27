"""DriveWriter: containment, protected paths, atomic writes, overwrite rules, limits."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.paths import Drive, DriveNotFound, DrivePathError
from app.writer import DriveWriteError, DriveWriter, normalize_extensions, write_supported

pytestmark = pytest.mark.skipif(not write_supported(), reason="needs POSIX dir_fd support")

KB = 1024


@pytest.fixture
def w(drive: Drive) -> DriveWriter:
    return DriveWriter(drive, max_bytes=KB, max_file_bytes=4 * KB)


def read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def no_temp_files(root: Path) -> bool:
    return not any(p.name.startswith(".drive-mcp-") for p in root.rglob("*"))


# -- write_file -------------------------------------------------------------------------


def test_create_new_file_with_parents(w: DriveWriter, drive_root: Path) -> None:
    out = w.write_file("notes/2025/baru/ide.md", "# Ide\nisi\n")
    assert out == {"status": "created", "path": "notes/2025/baru/ide.md", "size": 10}
    assert read(drive_root, "notes/2025/baru/ide.md") == "# Ide\nisi\n"
    assert no_temp_files(drive_root)


def test_leading_slash_means_drive_root(w: DriveWriter, drive_root: Path) -> None:
    out = w.write_file("/etc/passwd.txt", "x")
    assert out["path"] == "etc/passwd.txt"
    assert (drive_root / "etc" / "passwd.txt").exists()
    assert not Path("/etc/passwd.txt").exists()


def test_file_mode_is_group_writable_for_filebrowser(w: DriveWriter, drive_root: Path) -> None:
    w.write_file("notes/mode.md", "x")
    assert stat.S_IMODE((drive_root / "notes/mode.md").stat().st_mode) == 0o664
    w.write_file("a/b/c.md", "x")
    assert stat.S_IMODE((drive_root / "a/b").stat().st_mode) == 0o775


def test_refuses_to_overwrite_by_default(w: DriveWriter, drive_root: Path) -> None:
    with pytest.raises(DriveWriteError, match="overwrite=true"):
        w.write_file("notes/kuliah.md", "baru")
    assert read(drive_root, "notes/kuliah.md").startswith("# Kuliah")
    assert no_temp_files(drive_root)


def test_explicit_overwrite_replaces_content_and_keeps_mode(w: DriveWriter, drive_root: Path) -> None:
    target = drive_root / "notes/kuliah.md"
    target.chmod(0o600)
    out = w.write_file("notes/kuliah.md", "ganti", overwrite=True)
    assert out["status"] == "overwritten" and out["size"] == 5
    assert target.read_text() == "ganti"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert no_temp_files(drive_root)


def test_overwrite_never_replaces_a_folder(w: DriveWriter) -> None:
    w.create_folder("notes/map.md")
    with pytest.raises(DriveWriteError, match="folder"):
        w.write_file("notes/map.md", "x", overwrite=True)


def test_size_limit_enforced(w: DriveWriter, drive_root: Path) -> None:
    w.write_file("notes/pas.md", "a" * KB)
    with pytest.raises(DriveWriteError, match="too large"):
        w.write_file("notes/besar.md", "a" * (KB + 1))
    assert not (drive_root / "notes/besar.md").exists()


def test_size_limit_counts_bytes_not_characters(w: DriveWriter) -> None:
    with pytest.raises(DriveWriteError, match="too large"):
        w.write_file("notes/emoji.md", "é" * (KB // 2 + 1))


@pytest.mark.parametrize("name", ["x.exe", "x.pdf", "x.docx", "x.json", "noext", "x.md.sh"])
def test_extension_allowlist(w: DriveWriter, name: str) -> None:
    with pytest.raises(DriveWriteError, match="not allowed for writing"):
        w.write_file(f"notes/{name}", "x")


def test_extension_is_configurable(drive: Drive, drive_root: Path) -> None:
    w = DriveWriter(drive, extensions=normalize_extensions(["json", ".CSV"]))
    w.write_file("data/a.json", "{}")
    w.write_file("data/b.csv", "a,b")
    with pytest.raises(DriveWriteError):
        w.write_file("data/c.md", "x")


def test_nul_and_invalid_text_rejected(w: DriveWriter) -> None:
    with pytest.raises(DriveWriteError, match="NUL"):
        w.write_file("notes/n.md", "a\x00b")
    with pytest.raises(DriveWriteError, match="UTF-8"):
        w.write_file("notes/s.md", "a\ud800b")
    with pytest.raises(DriveWriteError, match="string"):
        w.write_file("notes/s.md", b"bytes")  # type: ignore[arg-type]


def test_temp_file_removed_when_write_fails(
    w: DriveWriter, drive_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        w.write_file("notes/gagal.md", "x")
    monkeypatch.undo()
    assert not (drive_root / "notes/gagal.md").exists()
    assert no_temp_files(drive_root)


def test_no_clobber_when_file_appears_during_write(
    w: DriveWriter, drive_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file created between the existence check and the commit must not be overwritten."""
    real_link = os.link

    def racing_link(src, dst, **kw):  # type: ignore[no-untyped-def]
        (drive_root / "notes" / "race.md").write_text("pemenang")
        return real_link(src, dst, **kw)

    monkeypatch.setattr(os, "link", racing_link)
    with pytest.raises(DriveWriteError, match="already exists"):
        w.write_file("notes/race.md", "kalah")
    monkeypatch.undo()
    assert read(drive_root, "notes/race.md") == "pemenang"
    assert no_temp_files(drive_root)


# -- names ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "notes/.hidden.md",
        ".secret/x.md",
        "lost+found/x.md",
        "notes/.obsidian/x.md",
        "notes/a\x01b.md",
        "notes/a\nb.md",
        "notes/a\x7fb.md",
        "notes/a\u202eb.md",
        "notes/ spasi.md",
        "notes/akhir /x.md",
        "notes/titik..md.",
        "notes/" + "a" * 256 + ".md",
        "/".join(["d"] * 20) + "/x.md",
        "",
        "/",
        ".",
    ],
)
def test_bad_names_rejected(w: DriveWriter, path: str) -> None:
    with pytest.raises(DrivePathError):
        w.write_file(path, "x")


def test_multibyte_name_length_counts_bytes(w: DriveWriter) -> None:
    with pytest.raises(DriveWriteError, match="too long"):
        w.write_file("notes/" + "é" * 130 + ".md", "x")


def test_backslash_is_a_separator_not_part_of_a_name(w: DriveWriter, drive_root: Path) -> None:
    w.write_file("notes\\win\\a.md", "x")
    assert (drive_root / "notes/win/a.md").exists()


# -- containment ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["../x.md", "notes/../../x.md", "notes/../../../etc/x.md", "..\\x.md", "a/./../../x.md"]
)
def test_traversal_rejected_by_every_operation(w: DriveWriter, drive_root: Path, path: str) -> None:
    for call in (
        lambda: w.write_file(path, "x"),
        lambda: w.append_file(path, "x", create_if_missing=True),
        lambda: w.create_folder(path),
        lambda: w.move("notes/kuliah.md", path),
        lambda: w.move(path, "notes/z.md"),
        lambda: w.delete(path),
    ):
        with pytest.raises(DriveWriteError, match="traversal"):
            call()
    assert not (drive_root.parent / "x.md").exists()


def test_symlinked_folder_to_outside_is_refused(w: DriveWriter, drive_root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.md").write_text("aman")
    (drive_root / "notes" / "keluar").symlink_to(outside, target_is_directory=True)
    for call in (
        lambda: w.write_file("notes/keluar/x.md", "x"),
        lambda: w.append_file("notes/keluar/keep.md", "x"),
        lambda: w.append_file("notes/keluar/new.md", "x", create_if_missing=True),
        lambda: w.create_folder("notes/keluar/sub"),
        lambda: w.move("notes/keluar/keep.md", "notes/dalam.md"),
        lambda: w.move("notes/kuliah.md", "notes/keluar/k.md"),
        lambda: w.delete("notes/keluar/keep.md"),
        lambda: w.delete("notes/keluar"),
        lambda: w.move("notes/keluar", "notes/lain"),
    ):
        with pytest.raises(DriveWriteError, match="symlink"):
            call()
    assert sorted(p.name for p in outside.iterdir()) == ["keep.md"]
    assert (outside / "keep.md").read_text() == "aman"


def test_symlink_inside_drive_is_also_refused_as_folder(w: DriveWriter, drive_root: Path) -> None:
    (drive_root / "alias").symlink_to(drive_root / "notes", target_is_directory=True)
    with pytest.raises(DriveWriteError, match="symlink"):
        w.write_file("alias/x.md", "x")
    assert not (drive_root / "notes" / "x.md").exists()


def test_symlink_alias_cannot_bypass_protected_area(w: DriveWriter, drive_root: Path) -> None:
    (drive_root / "courses" / "_lms").mkdir()
    (drive_root / "courses" / "_lms" / "jadwal.md").write_text("bot")
    (drive_root / "alias").symlink_to(drive_root / "courses" / "_lms", target_is_directory=True)
    with pytest.raises(DriveWriteError):
        w.write_file("alias/jadwal.md", "x", overwrite=True)
    assert read(drive_root, "courses/_lms/jadwal.md") == "bot"


def test_symlink_file_target_is_never_followed(w: DriveWriter, drive_root: Path, tmp_path: Path) -> None:
    secret = tmp_path / "rahasia.md"
    secret.write_text("rahasia")
    (drive_root / "notes" / "link.md").symlink_to(secret)
    with pytest.raises(DriveWriteError, match="symlink"):
        w.write_file("notes/link.md", "x", overwrite=True)
    with pytest.raises(DriveWriteError, match="symlink"):
        w.append_file("notes/link.md", "x")
    with pytest.raises(DriveWriteError, match="symlink"):
        w.delete("notes/link.md")
    with pytest.raises(DriveWriteError, match="symlink"):
        w.move("notes/link.md", "notes/link2.md")
    assert secret.read_text() == "rahasia"
    assert (drive_root / "notes" / "link.md").is_symlink()


def test_dangling_symlink_is_not_created_through(w: DriveWriter, drive_root: Path, tmp_path: Path) -> None:
    (drive_root / "notes" / "hantu.md").symlink_to(tmp_path / "belum-ada.md")
    with pytest.raises(DriveWriteError, match="symlink"):
        w.write_file("notes/hantu.md", "x")
    assert not (tmp_path / "belum-ada.md").exists()


def test_symlink_swapped_in_after_validation_cannot_escape(
    w: DriveWriter, drive_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TOCTOU: replace a parent folder by a symlink right before the write happens."""
    outside = tmp_path / "outside"
    outside.mkdir()
    real_open = os.open
    state = {"swapped": False}

    def swapping_open(path, flags, mode=0o777, *, dir_fd=None):  # type: ignore[no-untyped-def]
        if path == "notes" and dir_fd is not None and not state["swapped"]:
            state["swapped"] = True
            os.rename(drive_root / "notes", drive_root / "notes.asli")
            (drive_root / "notes").symlink_to(outside, target_is_directory=True)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swapping_open)
    with pytest.raises(DriveWriteError, match="symlink"):
        w.write_file("notes/x.md", "x")
    monkeypatch.undo()
    assert list(outside.iterdir()) == []


# -- protected paths --------------------------------------------------------------------


@pytest.fixture
def lms(drive_root: Path) -> Path:
    base = drive_root / "courses" / "_lms"
    base.mkdir(parents=True)
    for name in ("snapshot.json", "jadwal.md", "matkul-aktif.md", "tugas-status.md"):
        (base / name).write_text("dari bot")
    return base


def test_lms_area_is_protected_for_every_operation(w: DriveWriter, lms: Path) -> None:
    for call in (
        lambda: w.write_file("courses/_lms/jadwal.md", "x", overwrite=True),
        lambda: w.write_file("courses/_lms/baru.md", "x"),
        lambda: w.write_file("courses/_lms/sub/baru.md", "x"),
        lambda: w.append_file("courses/_lms/tugas-status.md", "x"),
        lambda: w.create_folder("courses/_lms/sub"),
        lambda: w.create_folder("courses/_lms"),
        lambda: w.delete("courses/_lms/snapshot.json"),
        lambda: w.move("courses/_lms/snapshot.json", "notes/s.md"),
        lambda: w.move("notes/kuliah.md", "courses/_lms/k.md"),
        lambda: w.move("notes/kuliah.md", "courses/_lms/snapshot.json", overwrite=True),
        lambda: w.move("courses/_lms/jadwal.md", "courses/_lms/jadwal2.md"),
        lambda: w.write_file("COURSES/_LMS/jadwal.md", "x", overwrite=True),
    ):
        with pytest.raises(DriveWriteError, match="protected"):
            call()
    assert sorted(p.name for p in lms.iterdir()) == [
        "jadwal.md", "matkul-aktif.md", "snapshot.json", "tugas-status.md"
    ]
    assert all(p.read_text() == "dari bot" for p in lms.iterdir())


def test_parents_of_protected_paths_cannot_be_moved_or_deleted(w: DriveWriter, lms: Path) -> None:
    for call in (
        lambda: w.move("courses", "arsip"),
        lambda: w.move("courses/_lms", "courses/lms-lama"),
        lambda: w.delete("courses"),
        lambda: w.delete("courses/_lms"),
    ):
        with pytest.raises(DriveWriteError, match="protected"):
            call()
    assert lms.is_dir()


def test_parent_of_protected_path_is_still_writable(w: DriveWriter, drive_root: Path, lms: Path) -> None:
    w.write_file("courses/catatan.md", "boleh")
    w.create_folder("courses/matkul-a")
    assert (drive_root / "courses/catatan.md").exists()


def test_other_courses_folders_stay_writable(w: DriveWriter, drive_root: Path, lms: Path) -> None:
    w.write_file("courses/_materi/basdat/bab1.md", "x")
    w.move("courses/_materi/basdat/bab1.md", "courses/_materi/basdat/bab-1.md")
    w.delete("courses/_materi/basdat/bab-1.md")


@pytest.mark.parametrize(
    "name", ["bridge.db", "state/bridge.db-wal", "x/BRIDGE.DB-SHM", "a.sqlite", "a.sqlite3-journal"]
)
def test_database_files_are_protected(w: DriveWriter, drive_root: Path, name: str) -> None:
    target = drive_root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"SQLite format 3")
    for call in (
        lambda: w.delete(name),
        lambda: w.move(name, "notes/ok.md"),
        lambda: w.move("notes/kuliah.md", name, overwrite=True),
        lambda: w.write_file(name, "x", overwrite=True),
    ):
        with pytest.raises(DriveWriteError):
            call()
    assert target.read_bytes() == b"SQLite format 3"


def test_extra_protected_paths(drive: Drive, drive_root: Path) -> None:
    w = DriveWriter(drive, protected_paths=("dokumen", "notes/kuliah.md"))
    for call in (
        lambda: w.write_file("dokumen/baru.txt", "x"),
        lambda: w.delete("dokumen/surat.txt"),
        lambda: w.append_file("notes/kuliah.md", "x"),
        lambda: w.move("notes", "catatan"),
    ):
        with pytest.raises(DriveWriteError, match="protected"):
            call()
    w.write_file("notes/lain.md", "boleh")


def test_drive_root_cannot_be_touched(w: DriveWriter) -> None:
    for call in (lambda: w.delete(""), lambda: w.move("", "x"), lambda: w.create_folder("/")):
        with pytest.raises(DriveWriteError, match="not the root"):
            call()


# -- append -----------------------------------------------------------------------------


def test_append_keeps_existing_text(w: DriveWriter, drive_root: Path) -> None:
    out = w.append_file("notes/kuliah.md", "- tambahan\n")
    assert out["status"] == "appended" and out["appended_bytes"] == 11
    text = read(drive_root, "notes/kuliah.md")
    assert text == "# Kuliah\nMateri basis data dan normalisasi.\n- tambahan\n"
    assert out["size"] == len(text.encode())


def test_append_adds_newline_only_when_missing(w: DriveWriter, drive_root: Path) -> None:
    (drive_root / "notes/tanpa.md").write_text("baris1")
    w.append_file("notes/tanpa.md", "baris2")
    assert read(drive_root, "notes/tanpa.md") == "baris1\nbaris2"
    w.append_file("notes/tanpa.md", "x", ensure_newline=False)
    assert read(drive_root, "notes/tanpa.md") == "baris1\nbaris2x"


def test_append_to_missing_file_fails_unless_requested(w: DriveWriter, drive_root: Path) -> None:
    with pytest.raises(DriveNotFound, match="create_if_missing"):
        w.append_file("notes/nol.md", "x")
    assert not (drive_root / "notes/nol.md").exists()
    with pytest.raises(DriveNotFound):
        w.append_file("folder-baru/nol.md", "x")
    assert not (drive_root / "folder-baru").exists()
    out = w.append_file("folder-baru/nol.md", "x", create_if_missing=True)
    assert out["status"] == "created" and read(drive_root, "folder-baru/nol.md") == "x"


def test_append_respects_per_file_limit(w: DriveWriter, drive_root: Path) -> None:
    (drive_root / "notes/penuh.md").write_text("a" * (4 * KB - 10) + "\n")
    with pytest.raises(DriveWriteError, match="limit per file"):
        w.append_file("notes/penuh.md", "b" * 20)
    assert len(read(drive_root, "notes/penuh.md")) == 4 * KB - 9
    w.append_file("notes/penuh.md", "b" * 9)
    with pytest.raises(DriveWriteError, match="too large"):
        w.append_file("notes/penuh.md", "b" * (KB + 1))


def test_append_rejects_empty_folder_and_wrong_type(w: DriveWriter) -> None:
    with pytest.raises(DriveWriteError, match="empty"):
        w.append_file("notes/kuliah.md", "")
    w.create_folder("notes/dir.md")
    with pytest.raises(DriveWriteError, match="folder"):
        w.append_file("notes/dir.md", "x")
    with pytest.raises(DriveWriteError, match="not allowed for writing"):
        w.append_file("courses/makalah.pdf", "x")


# -- create_folder ----------------------------------------------------------------------


def test_create_folder_and_idempotence(w: DriveWriter, drive_root: Path) -> None:
    assert w.create_folder("proyek/baru/dalam") == {
        "status": "created", "path": "proyek/baru/dalam", "type": "directory"
    }
    assert stat.S_IMODE((drive_root / "proyek/baru/dalam").stat().st_mode) == 0o775
    assert w.create_folder("proyek/baru/dalam")["status"] == "exists"


def test_create_folder_over_a_file_fails(w: DriveWriter) -> None:
    with pytest.raises(DriveWriteError, match="already exists"):
        w.create_folder("notes/kuliah.md")
    with pytest.raises(DriveWriteError, match="symlink|not a folder"):
        w.create_folder("notes/kuliah.md/anak")


# -- move -------------------------------------------------------------------------------


def test_move_file_rename_and_relocate(w: DriveWriter, drive_root: Path) -> None:
    out = w.move("notes/kuliah.md", "arsip/2025/kuliah-lama.md")
    assert out["status"] == "moved" and out["path"] == "arsip/2025/kuliah-lama.md"
    assert out["from"] == "notes/kuliah.md" and out["type"] == "file" and out["size"] > 0
    assert not (drive_root / "notes/kuliah.md").exists()
    assert read(drive_root, "arsip/2025/kuliah-lama.md").startswith("# Kuliah")


def test_move_folder(w: DriveWriter, drive_root: Path) -> None:
    out = w.move("notes/sub", "arsip/sub-baru")
    assert out["type"] == "directory"
    assert (drive_root / "arsip/sub-baru/deep.txt").exists() and not (drive_root / "notes/sub").exists()


def test_move_conflicts_need_explicit_overwrite(w: DriveWriter, drive_root: Path) -> None:
    (drive_root / "notes/a.md").write_text("A")
    (drive_root / "notes/b.md").write_text("B")
    with pytest.raises(DriveWriteError, match="already exists"):
        w.move("notes/a.md", "notes/b.md")
    assert read(drive_root, "notes/a.md") == "A" and read(drive_root, "notes/b.md") == "B"
    out = w.move("notes/a.md", "notes/b.md", overwrite=True)
    assert out["replaced_existing"] is True
    assert read(drive_root, "notes/b.md") == "A" and not (drive_root / "notes/a.md").exists()


def test_move_never_replaces_or_is_replaced_as_folder(w: DriveWriter, drive_root: Path) -> None:
    with pytest.raises(DriveWriteError, match="already exists"):
        w.move("notes/sub", "dokumen")
    for src, dst in (("notes/sub", "dokumen"), ("notes/kuliah.md", "dokumen"), ("dokumen", "notes/kuliah.md")):
        with pytest.raises(DriveWriteError, match="only replaces a file with a file"):
            w.move(src, dst, overwrite=True)
    assert (drive_root / "dokumen/surat.txt").exists() and (drive_root / "notes/sub/deep.txt").exists()


def test_move_into_itself_or_same_path(w: DriveWriter) -> None:
    with pytest.raises(DriveWriteError, match="into itself"):
        w.move("notes", "notes/dalam")
    with pytest.raises(DriveWriteError, match="same path"):
        w.move("notes/kuliah.md", "/notes//kuliah.md")


def test_move_missing_source(w: DriveWriter, drive_root: Path) -> None:
    with pytest.raises(DriveNotFound):
        w.move("notes/tidak-ada.md", "arsip/x.md")
    with pytest.raises(DriveNotFound):
        w.move("tidak/ada/x.md", "arsip/x.md")
    assert not (drive_root / "arsip").exists()


def test_move_does_not_see_hidden_files(w: DriveWriter, drive_root: Path) -> None:
    with pytest.raises(DriveWriteError, match="hidden"):
        w.move(".secret.txt", "notes/terbuka.txt")
    with pytest.raises(DriveWriteError, match="hidden"):
        w.move("notes/kuliah.md", ".disembunyikan.md")
    assert (drive_root / ".secret.txt").exists()


def test_move_allows_any_file_type(w: DriveWriter, drive_root: Path) -> None:
    w.move("courses/makalah.pdf", "arsip/makalah.pdf")
    w.move("courses/laporan.docx", "arsip/laporan.docx")
    assert (drive_root / "arsip/makalah.pdf").exists()


# -- delete -----------------------------------------------------------------------------


def test_delete_file(w: DriveWriter, drive_root: Path) -> None:
    out = w.delete("notes/kuliah.md")
    assert out["status"] == "deleted" and out["type"] == "file" and out["size"] > 0
    assert not (drive_root / "notes/kuliah.md").exists()


def test_delete_empty_folder_only(w: DriveWriter, drive_root: Path) -> None:
    w.create_folder("kosong")
    assert w.delete("kosong")["type"] == "directory"
    assert not (drive_root / "kosong").exists()
    with pytest.raises(DriveWriteError, match="not empty"):
        w.delete("notes")
    assert (drive_root / "notes/kuliah.md").exists()


def test_delete_folder_with_only_hidden_content_is_refused(w: DriveWriter, drive_root: Path) -> None:
    (drive_root / "hanya-hidden").mkdir()
    (drive_root / "hanya-hidden" / ".obsidian").write_text("x")
    with pytest.raises(DriveWriteError, match="not empty"):
        w.delete("hanya-hidden")
    assert (drive_root / "hanya-hidden" / ".obsidian").exists()


def test_delete_missing(w: DriveWriter) -> None:
    with pytest.raises(DriveNotFound):
        w.delete("notes/tidak-ada.md")
    with pytest.raises(DriveNotFound):
        w.delete("tidak/ada.md")


def test_delete_cannot_touch_hidden_or_lost_found(w: DriveWriter, drive_root: Path) -> None:
    with pytest.raises(DriveWriteError, match="hidden"):
        w.delete(".secret.txt")
    with pytest.raises(DriveWriteError, match="hidden"):
        w.delete("lost+found/orphan.txt")
    assert (drive_root / ".secret.txt").exists() and (drive_root / "lost+found/orphan.txt").exists()


# -- misc -------------------------------------------------------------------------------


def test_normalize_extensions() -> None:
    assert normalize_extensions(["MD", " .Txt", "", "md"]) == (".md", ".txt")
    with pytest.raises(ValueError):
        normalize_extensions(["a/b"])
    with pytest.raises(ValueError):
        normalize_extensions(["."])
