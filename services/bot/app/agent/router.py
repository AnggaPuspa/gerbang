"""Deterministic tool-group selection: offer the model only the tools it can need.

No model call. Rules are keyword based and err on the side of offering more:
an unclear, mixed or very short request gets every tool. The runner opens all
tools when the model asks for one that was not offered, so a wrong guess costs
one step, not a failure.
"""
from __future__ import annotations

import re
from typing import Iterable

from app.lms.parse import normalize
from app.uploads.intent import is_upload_intent

_PREVIEW_INTENT = re.compile(
    r"\b(buka|bukain|bukakan|preview|pratinjau|lihat file|baca file)\b"
)

# Delete/move wording: needs the Drive tools (mcp_delete_path, mcp_move_path), also for
# short follow-ups such as "gak jadi, hapus aja" that point at the previous result.
_FILE_ACTION_INTENT = re.compile(
    r"\b(hapus\w*|buang\w*|singkirkan|batal\w*|(?:gak|ga|nggak|engga|enggak|tidak) jadi|"
    r"delete|remove|pindah\w*|rename|ganti nama)\b"
)

# Tools offered with every selection (cross-domain basics).
CORE_TOOLS: frozenset[str] = frozenset({"memory_banks"})

# domain -> tool groups it opens
DOMAIN_GROUPS: dict[str, frozenset[str]] = {
    "memory": frozenset({"memory"}),
    "lms": frozenset({"lms"}),
    "drive": frozenset({"drive", "mcp"}),
    "note": frozenset({"note", "memory"}),
    "routine": frozenset({"routine"}),
}

_PATTERNS: dict[str, re.Pattern[str]] = {
    "lms": re.compile(
        r"\b(tugas(?:nya)?|deadline|dead line|kuliah|matkul|mata kuliah|jadwal kuliah|jadwal|dosen|"
        r"ruang|quiz|kuis|nilai|pengumuman|materi|lms|moodle|kumpul\w*|ngumpul\w*|submit|"
        r"uts|uas|praktikum|forum|sks|semester|modul|pertemuan|instruksinya|instruksi\s+(?:tugas|soal|uts|uas|praktikum))\b"
    ),
    "drive": re.compile(
        r"\b(drive|file|folder|dokumen|pdf|docx?|xlsx?|pptx?|zip|filebrowser|unduh|download|"
        r"direktori|lampiran|attachment|unggah\w*|upload\w*|up ke|simpan(?:in|kan)? ke|"
        r"kirim(?:in)?\s+(?:file|dokumen))\b"
        r"|[\w.-]+/[\w./ -]*\.[a-z0-9]{2,5}\b|\b\w+\.(?:pdf|docx?|xlsx?|md|txt|zip)\b"
    ),
    "memory": re.compile(
        r"\b(memori|memory|second brain|secondbrain|bank|ingat|ingatan|proyek|project|progres|"
        r"progress|perkembangan|update terakhir|fitur|app-alpha|wyn[_ -]academy|gamma|hindsight|"
        r"riwayat|keputusan|rangkum|ringkas\w*|catatan lama|pernah)\b"
    ),
    "note": re.compile(r"\b(catat|catatan|note|simpan(?:in|kan)?|tulis(?:kan)?|jot)\b"),
    "routine": re.compile(
        r"\b(rutinitas|routine|pengingat|reminder|ingatkan|jadwalkan|setiap|tiap|otomatis|"
        r"jeda|lanjutkan rutinitas|hapus rutinitas)\b"
    ),
}

# "kumpulkan kedua tugas ini": the files are already saved or remembered, so the Drive tools
# (and the Drive copy of a saved upload) are needed next to the LMS ones.
_SUBMIT_SAVED = re.compile(
    r"\b(?:kumpul\w*|ngumpul\w*|submit)\b.*\b(?:kedua|ketiga|semua|dua|tiga|berkas|itu|ini|tadi)\b"
)

_SHORT_WORDS = 6
_FOLLOWUP = re.compile(
    r"^(iya|ya|yap|oke|ok|sip|lanjut|boleh|yang|nomor|no\.?|\d+|kirim|tadi|itu|ini|coba lagi)\b"
)
MAX_DOMAINS_FILTERED = 2


def _match(text: str) -> set[str]:
    # Hyphenated names (bank "drive-hindsight-bridge", folder "courses") are one word,
    # so they do not trigger the domains of the words inside them.
    norm = re.sub(r"(?<=[a-z0-9])-(?=[a-z0-9])", "_", normalize(text or ""))
    return {name for name, pat in _PATTERNS.items() if pat.search(norm)}


def _history_text(context: Iterable[dict], limit: int = 2) -> str:
    texts: list[str] = []
    for m in list(context)[-limit:]:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, str):
            texts.append(content)
    return "\n".join(texts)


def select_groups(
    text: str,
    context: Iterable[dict] = (),
    *,
    has_images: bool = False,
    attachment: bool = False,
    recent: bool = False,
) -> frozenset[str] | None:
    """Tool groups to offer, or None for every tool."""
    if has_images:
        return None
    domains = _match(text)
    if is_upload_intent(text):
        domains.add("drive")  # 'simpan foto tadi' has no 'ke', but needs drive_upload
    if _PREVIEW_INTENT.search(normalize(text or "")):
        domains.add("drive")  # 'buka Pedoman TA' needs drive_preview
    if "routine" not in domains and _FILE_ACTION_INTENT.search(normalize(text or "")):
        domains.add("drive")  # 'hapus rutinitas' stays a routine request
    if attachment or ("lms" in domains and _SUBMIT_SAVED.search(normalize(text or ""))):
        domains |= {"lms", "drive"}
    words = len((text or "").split())
    if not domains or (words <= _SHORT_WORDS and _FOLLOWUP.search(normalize(text or ""))):
        # Short follow-up or no signal: look at the previous turn, else offer everything.
        domains |= _match(_history_text(context))
    if not domains:
        return None
    if len(domains) > MAX_DOMAINS_FILTERED:
        return None
    groups: set[str] = set()
    for d in domains:
        groups |= DOMAIN_GROUPS[d]
    if recent:
        groups |= DOMAIN_GROUPS["drive"]  # a remembered attachment may be saved with any phrasing
    return frozenset(groups)
