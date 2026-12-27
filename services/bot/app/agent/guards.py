"""Run-time guards of the agent loop: repeated tool calls and unsupported success claims.

Both are deterministic, make no model call and never run an action themselves.
They keep no user text beyond the current run.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

MAX_SAME_TOOL_FAILURES = 3
MAX_SAME_ARGS_FAILURES = 2

MSG_DUPLICATE = (
    "Panggilan ini sudah dilakukan dengan argumen yang sama dan hasilnya ada di atas. "
    "Jangan ulangi: pakai hasil itu, ganti strategi (kata kunci atau tool lain), "
    "atau jawab pengguna."
)
MSG_SAME_FAILED = (
    "Panggilan ini sudah gagal dua kali dengan argumen yang sama. Jangan ulangi; coba "
    "tool atau sumber lain, atau sampaikan kendalanya ke pengguna."
)
MSG_TOOL_FAILED = (
    "Tool ini sudah gagal 3 kali pada permintaan ini. Pakai alternatif atau jelaskan "
    "kendalanya ke pengguna."
)


def is_failure(kind: str, text: str) -> bool:
    return kind == "error" or (text or "").lstrip().startswith("Error")


def _canonical(raw_args: str | None) -> str:
    raw = (raw_args or "").strip()
    if not raw:
        return "{}"
    try:
        return json.dumps(json.loads(raw), sort_keys=True, ensure_ascii=False)
    except (ValueError, TypeError):
        return raw


class LoopGuard:
    """Stops identical repeated calls and repeated failures of one tool in a single run."""

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], list] = {}  # key -> [count, last_failed]
        self._failures: dict[str, int] = {}
        self.blocked = 0

    def check(self, name: str, raw_args: str | None) -> str | None:
        """Return the message to give the model instead of running the call, or None."""
        if self._failures.get(name, 0) >= MAX_SAME_TOOL_FAILURES:
            self.blocked += 1
            return MSG_TOOL_FAILED
        entry = self._seen.get((name, _canonical(raw_args)))
        if entry is None:
            return None
        count, last_failed = entry
        if not last_failed:
            self.blocked += 1
            return MSG_DUPLICATE
        if count >= MAX_SAME_ARGS_FAILURES:
            self.blocked += 1
            return MSG_SAME_FAILED
        return None

    def record(self, name: str, raw_args: str | None, kind: str, text: str) -> None:
        failed = is_failure(kind, text)
        key = (name, _canonical(raw_args))
        entry = self._seen.setdefault(key, [0, False])
        entry[0] += 1
        entry[1] = failed
        if failed:
            self._failures[name] = self._failures.get(name, 0) + 1


# ------------------------------------------------------------ answer check

@dataclass(frozen=True)
class ToolRecord:
    name: str
    kind: str  # "result" | "error" | "confirm"
    text: str
    writes: bool  # the tool can change data (risk WRITE or DESTRUCTIVE)
    args: str = ""  # raw call arguments (JSON), used only for the session trace


# action category -> (words in the user request that make it an action request,
#                     patterns that claim it is done,
#                     predicate: did a tool really do it)
_REQUEST = {
    "save": re.compile(r"\b(simpan\w*|catat(?:kan|in)?|buat(?:kan|in)?|bikin\w*|tambah\w*|tulis\w*|ingat(?:kan|in)?|ubah\w*)\b"),
    "send": re.compile(r"\b(kirim\w*|ambil\w*|unduh\w*|download\w*)\b"),
    "delete": re.compile(r"\b(hapus\w*|buang\w*|delete|remove)\b"),
    "submit": re.compile(r"\b(kumpul\w*|ngumpul\w*|submit\w*|setor\w*|upload\w*|unggah\w*)\b"),
}
_CLAIM = {
    "save": re.compile(
        r"\b(tersimpan|disimpan|dicatat|terbuat|dibuat|ditambahkan|"
        r"(?:sudah|telah|berhasil)\s+(?:(?:aku|saya|ku)\s*)?(?:simpan|catat|buat|tambah)\w*)\b"
    ),
    "send": re.compile(
        r"\b(terkirim|dikirim|(?:sudah|telah|berhasil)\s+(?:(?:aku|saya|ku)\s*)?(?:kirim|unduh|ambil)\w*)\b"
    ),
    "delete": re.compile(
        r"\b(terhapus|dihapus|(?:sudah|telah|berhasil)\s+(?:(?:aku|saya|ku)\s*)?(?:hapus|buang)\w*)\b"
    ),
    "submit": re.compile(
        r"\b(terkumpul|dikumpulkan|(?:sudah|telah|berhasil)\s+(?:(?:aku|saya|ku)\s*)?(?:kumpul|submit|setor)\w*)\b"
    ),
}
_NEGATION = re.compile(
    r"\b(belum|tidak|bukan|gagal|batal|jangan|akan|mau|perlu|ingin|kalau|jika|apakah|"
    r"mohon|silakan|bisa|dapat|tanpa)\b"
)
_SENTENCE = re.compile(r"(?<=[.!?\n])\s+")
NOTE_PREFIX = "Catatan: aku tidak melihat hasil sukses dari tool"
_NOTE = {
    "save": "disimpan",
    "send": "dikirim",
    "delete": "dihapus",
    "submit": "dikumpulkan",
}


def _tool_category(name: str) -> set[str]:
    cats: set[str] = set()
    n = name.lower()
    if n in ("lms_tugas_kumpul",):
        cats.add("submit")
    if n == "drive_send":
        cats.add("send")
    if n == "lms_materi_ambil":
        cats |= {"send", "save"}
    if n == "lms_tugas_detail":
        cats.add("save")
    if n == "drive_upload":
        cats |= {"save", "submit"}
    if any(w in n for w in ("delete", "hapus", "remove")):
        cats.add("delete")
    elif n.startswith(("memory_retain", "note_", "routine_", "mcp_")):
        cats.add("save")
    if n.startswith("mcp_") and any(w in n for w in ("move", "rename", "copy", "write", "create", "append")):
        cats.add("save")
    return cats


def _upload_saved(text: str) -> bool:
    """drive_upload result with at least one saved file (single, routed with a 'Folder:' note, or batch)."""
    if text.startswith("Tersimpan 0 dari"):
        return False
    return text.startswith(("Tersimpan", "Sudah tersimpan sebelumnya")) or "\nTersimpan di Drive" in text


def _succeeded(rec: ToolRecord) -> bool:
    if rec.kind != "result" or not rec.writes:
        return False
    text = rec.text.lstrip()
    if text.startswith(("Error", "Gagal", "Belum", "Ditolak", "LMS menolak", "Tidak ", "Tidak bisa")):
        return False
    if rec.name == "lms_tugas_kumpul" and not text.startswith("Berhasil"):
        return False
    if rec.name == "drive_upload" and not _upload_saved(text):
        return False  # soft refusals (ASK_FOLDER, BAD_FOLDER, TOO_BIG) are plain results
    if rec.name == "lms_tugas_detail":
        from app.agent.lms_detail_save import save_succeeded  # lazy: heavy imports

        if not save_succeeded(rec.text):
            return False
    return True


def detect_unbacked_claims(answer: str, request: str, records: list[ToolRecord]) -> list[str]:
    """Return the action kinds the answer claims as done without a matching tool success.

    Only runs on action requests and ignores negated or conditional sentences. A pending
    confirmation card for a tool counts as the model having called it.
    """
    if not answer or not answer.strip():
        return []
    req = (request or "").lower()
    done: set[str] = set()
    for rec in records:
        if _succeeded(rec) or rec.kind == "confirm":
            done |= _tool_category(rec.name)
    unsupported: list[str] = []
    for cat, claim in _CLAIM.items():
        if cat in done or not _REQUEST[cat].search(req):
            continue
        for sentence in _SENTENCE.split(answer):
            low = sentence.lower()
            if claim.search(low) and not _NEGATION.search(low):
                unsupported.append(cat)
                break
    return unsupported


def verify_answer(answer: str, request: str, records: list[ToolRecord]) -> str:
    """Append an honest note when the answer claims an action no tool confirmed.

    Used only on answers that were not retried (e.g. a limit summary). Returns the
    answer, with a note appended when needed.
    """
    unsupported = detect_unbacked_claims(answer, request, records)
    if not unsupported:
        return answer
    what = ", ".join(_NOTE[c] for c in unsupported)
    return (
        f"{answer.rstrip()}\n\n{NOTE_PREFIX} untuk aksi "
        f"yang diminta (belum ada yang benar-benar {what}), jadi anggap belum dilakukan."
    )
