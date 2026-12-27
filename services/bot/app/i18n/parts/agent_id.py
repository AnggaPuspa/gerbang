"""Indonesian agent strings (catalog `id`, namespace `agent`)."""
from __future__ import annotations

# Errors
AGENT_BUSY = "AI lagi penuh, coba lagi sebentar ya."
AGENT_ACTION_NOTE = "Catatan: tadi sudah berhasil, {action}"
AGENT_TIMEOUT = "Butuh waktu terlalu lama, coba lagi atau pecah jadi permintaan lebih kecil."

# Status lines shown while the agent works
STATUS_THINKING = "🧠 Berpikir…"
STATUS_MEMORY = "🔎 Cari di memori…"
STATUS_LMS = "🎓 Cek LMS…"
STATUS_FILES = "🗂 Cari file…"
STATUS_ROUTINE = "⏰ Atur rutinitas…"

# Button labels
BTN_SAVE_MEMORY = "📝 Simpan ke Memori"
BTN_SAVE_NOTE = "💾 Simpan ke Second Brain"
BTN_OPEN_LMS = "🎓 Buka Hub LMS"
BTN_MANAGE_ROUTINE = "⏰ Kelola Routine"
BTN_NEW_CHAT = "🆕 Obrolan Baru"
BTN_CONFIRM = "Ya, lanjut"
BTN_CONFIRM_SUBMIT = "Ya, kirim ke LMS"
BTN_CANCEL = "Batal"

# Confirmation and result texts
CONFIRM_TITLE = "Konfirmasi dulu ya:"
CONFIRM_PROMPT = "Lanjutkan tindakan ini?"
CONFIRM_CANCELLED = "Dibatalkan."
CONFIRM_EXPIRED = "Konfirmasi sudah kedaluwarsa, minta lagi ya."
CONFIRM_UNKNOWN = "Konfirmasi tidak dikenal atau sudah dipakai."
CONFIRM_DONE = "Selesai."
CONFIRM_CONTEXT_USER = "(Pengguna menyetujui aksi yang diminta)"
CONFIRM_CANCEL_CONTEXT_USER = "(Pengguna membatalkan aksi yang diminta)"
CONFIRM_CANCEL_CONTEXT = "Pengguna membatalkan aksi itu; tidak dijalankan."
CONFIRM_WAITING_CONTEXT = "Menunggu konfirmasi pengguna (Setuju atau Batal); aksi belum dijalankan."
CONFIRM_PENDING_RESULT = "menunggu konfirmasi pengguna"
CONFIRM_SKIPPED_RESULT = "dibatalkan, tunggu konfirmasi"
NEW_CHAT_STARTED = "Obrolan baru dimulai."

# Routine runs
QUIET_NOTICE = "Tidak ada yang perlu dilaporkan."

# Limit-stop notes
LIMIT_SUMMARY_HINT = "rangkum yang sudah ada dan sebutkan apa yang belum selesai"
LIMIT_STEPS_NOTE = "Batas langkah tercapai, ini yang sudah didapat."
LIMIT_TOOLS_NOTE = "Batas pemakaian alat tercapai, ini yang sudah didapat."
LIMIT_TIME_NOTE = "Batas waktu tercapai, ini yang sudah didapat."
LIMIT_FIXED_MESSAGE = (
    "Aku sudah mencapai batas kerja untuk permintaan ini. "
    "Coba pecah jadi permintaan yang lebih kecil."
)

# Routine tools (task 7.3)
ROUTINE_TOOL_NOT_FOUND = "Error: rutinitas tidak ditemukan"
ROUTINE_TOOL_LIMIT = "Error: batas 20 rutinitas tercapai"
ROUTINE_TOOL_PAST = "Error: waktu sudah lewat"
ROUTINE_TOOL_BUSY = "Sedang berjalan."
ROUTINE_TOOL_RUN_STARTED = "Dijalankan sekarang, hasilnya dikirim ke chat."
ROUTINE_TOOL_EMPTY = "Belum ada rutinitas."
ROUTINE_TOOL_UNAVAILABLE = "Error: fitur rutinitas belum siap"
ROUTINE_TOOL_NOTHING_TO_UPDATE = "Error: tidak ada yang diubah, isi name, schedule, atau prompt"
ROUTINE_TOOL_RESUME_PAST = (
    "Error: rutinitas #{id} tidak bisa dilanjutkan karena waktunya sudah lewat. "
    "Ubah jadwalnya dulu dengan routine_update."
)
ROUTINE_TOOL_DONE = "Error: rutinitas #{id} sudah selesai, ubah jadwalnya untuk mengaktifkan lagi"
ROUTINE_RULE_EXPLANATIONS = {
    "name": "name harus 1 sampai 60 karakter",
    "purpose": "prompt wajib diisi dan maksimal 1000 karakter",
    "kind": "kind harus agent atau reminder",
    "scope": "scope tidak valid untuk jenis ini",
    "schedule_kind": "schedule.type harus once, daily, atau weekly",
    "timezone": "schedule.timezone bukan zona waktu IANA yang dikenal",
    "weekdays": "schedule.weekdays wajib untuk weekly (angka 1 sampai 7, Senin = 1) dan tidak boleh ada untuk jenis lain",
    "date": "schedule.date (YYYY-MM-DD) wajib untuk once dan tidak boleh ada untuk jenis lain",
}

# Telegram handlers (task 9.1)
EMPTY_ANSWER = "Aku belum punya jawaban untuk itu, coba tanya dengan cara lain ya."
IMAGE_DEFAULT_PROMPT = "Apa isi gambar ini? Jelaskan singkat."
IMAGE_CONTEXT_TAG = "[gambar]"
IMAGE_UNSUPPORTED = "Jenis gambar ini belum bisa kubaca. Kirim JPG, PNG, atau WebP ya."
IMAGE_TOO_BIG = "Gambarnya terlalu besar, kirim yang lebih kecil ya."
IMAGE_DOWNLOAD_FAILED = "Gambarnya gagal diunduh, coba kirim lagi ya."
IMAGE_UNAVAILABLE = "Aku belum bisa membaca gambar sekarang, coba lagi nanti ya."
SAVE_DONE = "Tersimpan."
SAVE_ALREADY = "Sudah disimpan."
SAVE_STALE = "Tombol ini sudah tidak berlaku."
SAVE_FAILED = "Gagal menyimpan, coba lagi ya."
SAVE_PATH_LINE = "<code>{path}</code>"
DOC_TOO_BIG = "File lebih dari 20 MB, tidak bisa diambil bot. Kirim yang lebih kecil."
DOC_ROW_TAG = "Diterima file:"
DOC_RECEIVED = (
    "File {name} ({size}) sudah kuterima. Bilang \"simpan ke Drive\" kalau mau "
    "disimpan, atau tanya isinya."
)

# Confirmed Drive action results (app/agent/confirm_format.py)
REASON_PROTECTED = "path itu dilindungi dan tidak bisa diubah lewat bot"
REASON_NOT_EMPTY = "folder tidak kosong (hanya folder kosong yang bisa dihapus)"
REASON_NOT_FOUND = "file atau folder tidak ditemukan"
REASON_EXISTS = "sudah ada file atau folder dengan nama itu"
REASON_READ_ONLY = "Drive dipasang read-only, jadi tidak bisa diubah"
REASON_WRITE_OFF = "mode tulis Drive sedang nonaktif"
REASON_TOO_LARGE = "ukurannya terlalu besar"
REASON_OVER_LIMIT = "ukurannya melebihi batas"
REASON_NOT_ALLOWED = "jenis file itu tidak boleh ditulis"
REASON_PERMISSION = "izin ditolak"
REASON_TIMEOUT = "waktu habis"
REASON_UNKNOWN = "terjadi kesalahan"
ACTION_DELETE = "menghapus"
ACTION_MOVE = "memindahkan"
ACTION_WRITE = "menyimpan file"
ACTION_APPEND = "menambahkan teks ke"
ACTION_CREATE_FOLDER = "membuat folder"
FAILED_PATH = "Gagal {action} {path}: {reason}."
FAILED_ACTION = "Gagal {action}: {reason}."
FAILED_GENERIC = "Gagal menjalankan aksi: {reason}."
DONE_FOLDER_DELETED = "Selesai, folder {path} sudah dihapus dari Drive."
DONE_FILE_DELETED = "Selesai, file {path}{tail} sudah dihapus dari Drive."
DONE_PATH_DELETED = "Selesai, {path} sudah dihapus dari Drive."
DONE_PATH_MOVED = "Selesai, {path} sudah dipindahkan."
DONE_RENAMED = "Selesai, {src} sudah diganti namanya menjadi {name}."
DONE_MOVED = "Selesai, {src} sudah dipindahkan ke {dst}."
FOLDER_EXISTS = "Folder {path} sudah ada, tidak ada yang diubah."
DONE_FOLDER_CREATED = "Selesai, folder {path} sudah dibuat."
DONE_APPENDED = "Selesai, teks sudah ditambahkan ke {path}."
DONE_FILE_UPDATED = "Selesai, file {path} sudah diperbarui di Drive."
DONE_FILE_CREATED = "Selesai, file {path} sudah dibuat di Drive."
