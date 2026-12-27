from __future__ import annotations

import pytest

from app.config import ConfigError, Settings, validate_project_banks
from app.mapping import BankMapper

MAPPER = BankMapper(("wiki-beta", "quiz-gamma", "app-delta", "app-alpha"))


@pytest.mark.parametrize(
    ("rel", "bank"),
    [
        ("notes/a.md", "notes"),
        ("notes/deep/er/b.TXT", "notes"),
        ("courses/_lms/snapshot.md", "courses"),
        ("courses/_lms/sem1/makalah.pdf", "courses"),
        ("projects/app-alpha/readme.md", "app-alpha"),
        ("projects/wiki-beta/docs/spec.pdf", "wiki-beta"),
        ("projects/quiz-gamma/x.txt", "quiz-gamma"),
        ("projects/app-delta/x.docx", "app-delta"),
    ],
)
def test_mapped_targets(rel: str, bank: str) -> None:
    target = MAPPER.target_for(rel)
    assert target is not None
    assert target.bank_id == bank
    assert target.document_id == "drive:" + rel
    assert target.tags == ("drive", bank)


@pytest.mark.parametrize(
    "rel",
    [
        "courses/laporan.docx",  # root files of courses
        "courses/_materi/bab1.md",
        "courses/_materi/basdat/bab1.pdf",
        "courses/datamining/t1.md",
        "courses/_lms",  # folder itself
        "courses/_lms/snapshot.json",  # unsupported extension
        "courses/_LMS/a.md",  # case-sensitive like the rest
        "courses/_lms.md",
        "courses/_lms-old/a.md",
        "dokumen/surat.pdf",  # dokumen/ is never auto-ingested
        "dokumen/notes/a.md",
        "personal/a.md",
        "projects/personal/diary.md",  # personal is never a target
        "projects/unknown/a.md",  # not on the allowlist
        "projects/app-alpha.md",  # directly under projects/
        "notes",  # folder itself
        "notes/a.png",  # unsupported extension
        "notes/README",  # no extension
        "notes/.obsidian/a.md",  # hidden folder
        "notes/.draft.md",  # hidden file
        "lost+found/a.md",
        "a.md",
        "",
    ],
)
def test_not_ingested(rel: str) -> None:
    assert MAPPER.target_for(rel) is None


def test_personal_and_seed_are_dropped_even_if_configured() -> None:
    mapper = BankMapper(("personal", "seed", "app-alpha"))
    assert mapper.project_banks == frozenset({"app-alpha"})
    assert mapper.target_for("projects/personal/a.md") is None
    assert mapper.target_for("projects/seed/a.md") is None
    with pytest.raises(ConfigError):
        validate_project_banks(("personal",))
    with pytest.raises(ConfigError):
        validate_project_banks(("seed",))
    with pytest.raises(ConfigError):
        validate_project_banks(("Bad Bank",))


def test_no_target_ever_carries_seed_tag() -> None:
    for rel in ["notes/a.md", "courses/_lms/a.md", "projects/app-alpha/a.md"]:
        target = MAPPER.target_for(rel)
        assert target is not None and "seed" not in target.tags


def test_ingest_roots_and_containment() -> None:
    assert MAPPER.ingest_roots() == [
        "notes",
        "courses/_lms",
        "projects/app-alpha",
        "projects/app-delta",
        "projects/quiz-gamma",
        "projects/wiki-beta",
    ]
    assert MAPPER.could_contain_targets("")
    assert MAPPER.could_contain_targets("projects")
    assert MAPPER.could_contain_targets("notes/sub")
    assert MAPPER.could_contain_targets("courses")
    assert MAPPER.could_contain_targets("courses/_lms/sub")
    assert not MAPPER.could_contain_targets("courses/_materi")
    assert not MAPPER.could_contain_targets("courses/datamining/x")
    assert not MAPPER.could_contain_targets("dokumen")
    assert not MAPPER.could_contain_targets("projects/personal")


def test_settings_from_env_requires_strong_token() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({})
    with pytest.raises(ConfigError):
        Settings.from_env({"DRIVE_MCP_TOKEN": "short"})
    s = Settings.from_env(
        {
            "DRIVE_MCP_TOKEN": "x" * 32,
            "HINDSIGHT_API_URL": "http://hindsight:8888/",
            "HINDSIGHT_API_TENANT_API_KEY": "tenant-secret-value",
            "INGEST_PROJECT_BANKS": "app-alpha, quiz-gamma",
        }
    )
    assert s.hindsight_api_url == "http://hindsight:8888"
    assert s.project_banks == ("app-alpha", "quiz-gamma")
    assert s.ingest_active
    assert "x" * 32 not in repr(s)
    assert "tenant-secret-value" not in repr(s)


def test_exclude_paths_use_segment_boundaries_and_apply_to_every_rule() -> None:
    m = BankMapper(
        ("app-alpha",),
        ("notes/drafts", "projects/app-alpha/archive", "courses/_lms/old"),
    )
    for rel in (
        "notes/drafts/a.md",
        "notes/drafts/deep/a.md",
        "projects/app-alpha/archive/a.md",
        "courses/_lms/old/a.md",
    ):
        assert m.target_for(rel) is None, rel
    for rel in (
        "notes/drafts-old/a.md",
        "notes/drafts.md",
        "notes/a.md",
        "projects/app-alpha/archive-2/a.md",
        "projects/app-alpha/readme.md",
        "courses/_lms/new/a.md",
    ):
        assert m.target_for(rel) is not None, rel
    assert m.is_excluded("notes/drafts") and not m.is_excluded("notes/drafts-old")
    assert not m.could_contain_targets("notes/drafts")
    assert m.could_contain_targets("notes")


def test_excluding_a_whole_root_removes_it_from_roots() -> None:
    m = BankMapper(("app-alpha",), ("projects/app-alpha",))
    assert m.ingest_roots() == ["notes", "courses/_lms"]


def test_exclude_paths_env_normalization() -> None:
    base = {"DRIVE_MCP_TOKEN": "x" * 32}
    assert Settings.from_env(base).exclude_paths == ()
    s = Settings.from_env(
        {**base, "INGEST_EXCLUDE_PATHS": " /notes//drafts/ , ,projects/app-alpha/archive/,notes/drafts"}
    )
    assert s.exclude_paths == ("notes/drafts", "projects/app-alpha/archive")
    assert Settings.from_env({**base, "INGEST_EXCLUDE_PATHS": " , "}).exclude_paths == ()


@pytest.mark.parametrize("value", ["notes/../dokumen", "..", "a/b/../c", "notes\x00md"])
def test_exclude_paths_reject_bad_entries(value: str) -> None:
    with pytest.raises(ConfigError, match="INGEST_EXCLUDE_PATHS") as exc:
        Settings.from_env({"DRIVE_MCP_TOKEN": "x" * 32, "INGEST_EXCLUDE_PATHS": value})
    assert "dokumen" not in str(exc.value)
