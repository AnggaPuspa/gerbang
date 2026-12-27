"""Auto-retry and honest fallback for answers that claim an action no tool did.

Pure helpers, no model calls. The correction message is internal: the runner adds it
to the working messages only, so it is never sent to the user or stored in chat context.
"""
from __future__ import annotations

import re

from app.agent.guards import NOTE_PREFIX

RETRY_MIN_SECONDS = 5.0  # no retry when less time than this is left

_NOTE_LINE = re.compile(re.escape(NOTE_PREFIX) + r"[^\n]*", re.IGNORECASE)

# kind -> (verb phrase for "belum benar-benar ...", example command)
_KIND_COPY = {
    "delete": ("menghapus", "hapus <nama file>"),
    "save": ("menyimpan", "simpan <isi atau nama file>"),
    "send": ("mengirim", "kirim <nama file>"),
    "submit": ("mengumpulkan", "kumpul <nama tugas>"),
}

_KIND_LABEL = {
    "delete": "hapus", "save": "simpan/pindah/upload", "send": "kirim", "submit": "kumpul",
}


def strip_guard_notes(text: str) -> str:
    """Remove every guard note line (idempotent); tidy the blank lines left behind."""
    if not text or NOTE_PREFIX.lower() not in text.lower():
        return text
    out = _NOTE_LINE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def has_guard_note(text: str) -> bool:
    return bool(text) and NOTE_PREFIX.lower() in text.lower()


def correction_message(kinds: list[str]) -> str:
    labels = ", ".join(_KIND_LABEL[k] for k in kinds)
    return (
        f"[koreksi sistem] Jawabanmu mengklaim aksi selesai ({labels}) tetapi tidak ada "
        "tool yang berhasil dipanggil di giliran ini. Panggil tool yang sesuai SEKARANG "
        "dengan path/argumen persis dari hasil tool sebelumnya, atau katakan jujur bahwa "
        "kamu tidak bisa. Jangan klaim selesai tanpa hasil tool yang sukses. Sistem "
        "menampilkan kartu konfirmasi untuk aksi berisiko secara otomatis."
    )


def fallback_text(kinds: list[str]) -> str:
    known = [k for k in kinds if k in _KIND_COPY] or ["save"]
    verbs = " atau ".join(_KIND_COPY[k][0] for k in known)
    example = _KIND_COPY[known[0]][1]
    return (
        f"Aku belum benar-benar {verbs} apa pun. "
        f"Coba ulangi perintahnya singkat saja, misalnya: {example}."
    )
