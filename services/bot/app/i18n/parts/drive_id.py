"""Indonesian messages of the Drive send tool (catalog `id`, namespace `drive`)."""
from __future__ import annotations

DRIVE_OFF = "Pengiriman file dari Drive belum aktif (DRIVE_ROOT_DIR kosong atau belum dimount)."

PATH_INVALID = (
    "Path tidak valid. Pakai path relatif dari root Drive, tanpa '..', "
    "tanpa awalan '/', tanpa huruf drive, backslash, atau titik dua."
)

PROTECTED_AREA = "File ini ada di area yang tidak boleh dikirim."

NOT_FOUND = "Tidak ditemukan: {path}"

NOT_A_FILE = "{path} bukan file."

TOO_LARGE_SEND = (
    "File {path} berukuran {size}, melebihi batas kirim {limit}. "
    "File tetap ada di Drive: {where}."
)

TELEGRAM_FAILED = "Gagal mengirim file ke Telegram. File belum terkirim."

SENT = "Terkirim: {name} ({size})."

CLOSE_MATCHES = "Tidak ketemu persis. Mungkin maksudnya:\n{items}"
