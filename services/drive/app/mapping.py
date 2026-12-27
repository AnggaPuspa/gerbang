"""Which Drive files are auto-ingested, and into which Hindsight bank.

    <notes>/**             -> bank <notes>        (GERBANG_BANK_NOTES, default notes)
    <courses>/_lms/**      -> bank <courses>      (GERBANG_BANK_COURSES, default courses;
                                                   other course folders are not ingested)
    projects/<bank>/**     -> bank <bank>, only for allowlisted banks
    everything else        -> not ingested (this includes dokumen/)

Paths under an INGEST_EXCLUDE_PATHS prefix are never ingested, whichever rule matches.

The profile bank (GERBANG_BANK_PROFILE, default profile) and the tag 'seed' are refused
no matter what.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.config import (
    COURSES_BANK,
    FORBIDDEN_BANKS,
    FORBIDDEN_TAGS,
    NOTES_BANK,
    normalize_exclude_paths,
)
from app.paths import is_under, is_visible_rel

INGEST_EXTENSIONS = frozenset({".md", ".txt", ".pdf", ".docx"})
DIRECT_FOLDERS = (NOTES_BANK,)
TUGAS_BANK = COURSES_BANK
TUGAS_INGEST_FOLDER = f"{COURSES_BANK}/_lms"
PROJECTS_FOLDER = "projects"
DOCUMENT_ID_PREFIX = "drive:"


@dataclass(frozen=True, slots=True)
class Target:
    bank_id: str
    document_id: str
    tags: tuple[str, ...]


def document_id_for(rel: str) -> str:
    return DOCUMENT_ID_PREFIX + rel


class BankMapper:
    def __init__(self, project_banks: Iterable[str], exclude_paths: Iterable[str] = ()) -> None:
        self.exclude_paths = tuple(normalize_exclude_paths(exclude_paths))
        self.project_banks = frozenset(
            b for b in project_banks if b and b not in FORBIDDEN_BANKS and b not in FORBIDDEN_TAGS
        )

    def is_excluded(self, rel: str) -> bool:
        """True when ``rel`` is, or lies below, an INGEST_EXCLUDE_PATHS prefix (segment boundaries)."""
        return any(is_under(rel, prefix) for prefix in self.exclude_paths)

    def bank_for(self, rel: str) -> str | None:
        """Bank for a normalized relative path, ignoring the file extension."""
        if not rel or not is_visible_rel(rel) or self.is_excluded(rel):
            return None
        parts = rel.split("/")
        bank: str | None = None
        if parts[0] in DIRECT_FOLDERS and len(parts) >= 2:
            bank = parts[0]
        elif parts[0] == TUGAS_BANK and len(parts) >= 3 and parts[1] == "_lms":
            bank = TUGAS_BANK
        elif parts[0] == PROJECTS_FOLDER and len(parts) >= 3 and parts[1] in self.project_banks:
            bank = parts[1]
        if bank is None or bank in FORBIDDEN_BANKS:
            return None
        return bank

    def target_for(self, rel: str) -> Target | None:
        """Ingest target for a file, or None when the file must not be ingested."""
        dot = rel.rfind(".")
        if dot <= rel.rfind("/") or rel[dot:].lower() not in INGEST_EXTENSIONS:
            return None
        bank = self.bank_for(rel)
        if bank is None:
            return None
        tags = tuple(t for t in ("drive", bank) if t not in FORBIDDEN_TAGS)
        return Target(bank_id=bank, document_id=document_id_for(rel), tags=tags)

    def ingest_roots(self) -> list[str]:
        """Folders that can contain ingestable files."""
        roots = [
            *DIRECT_FOLDERS,
            TUGAS_INGEST_FOLDER,
            *(f"{PROJECTS_FOLDER}/{b}" for b in sorted(self.project_banks)),
        ]
        return [r for r in roots if not self.is_excluded(r)]

    def could_contain_targets(self, rel: str) -> bool:
        """True when a folder is an ingest root, lies inside one, or contains one."""
        if not is_visible_rel(rel) or self.is_excluded(rel):
            return False
        return any(
            rel == "" or rel == root or rel.startswith(root + "/") or root.startswith(rel + "/")
            for root in self.ingest_roots()
        )
