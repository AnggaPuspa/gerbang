"""Shared Indonesian UI strings (button labels and short notices).

Other tasks append their own constants here. Keep each label within the
limits enforced by ``app.ui.kit`` (20 characters, 24 when alone in a row).
"""

from app.tz import TZ_LABEL

# --- Navigation labels ---
BACK = "« Kembali"
MENU = "🏠 Menu"
REFRESH = "🔄 Refresh"

# --- Common action labels ---
CANCEL = "Batal"
YES_DELETE = "Ya, hapus"
DELETE = "🗑 Hapus"
UNDO = "↩️ Undo"
LAST_FIVE = "📋 5 Terakhir"

# --- Short notices (toasts and one-line replies) ---
STALE_BUTTON = "Tombol itu sudah kedaluwarsa."
PROMPT_EXPIRED = "Permintaan itu sudah kedaluwarsa. Mulai lagi dari /menu ya."
UNKNOWN_BUTTON = "Tombol itu nggak dikenal. Buka /menu ya."
BUTTON_ERROR = "Gagal membuka layar itu. Coba lagi ya."

# --- Home_Card and command menu (home.py) ---
HOME_TEXT = "<b>🧠 Recall</b>\nSecond brain-mu: catat, tanya, belajar."
HOME_ASK = "💬 Tanya Memori"
HOME_LAST = "📝 5 Catatan Terakhir"
HOME_LMS = "🎓 Kuliah / LMS"
HOME_ROUTINES = "⏰ Rutinitas"
HOME_STUDY = "📚 Belajar"
HOME_STATUS = "⚙️ Status & Model"
HOME_ALL_COMMANDS = "📖 Semua Perintah"
UNKNOWN_COMMAND_HINT = "Perintah nggak dikenal. Buka /menu ya."
ASK_PROMPT_TEXT = "💬 Mau tanya apa? Balas pesan ini dengan pertanyaanmu."
ASK_PROMPT_PLACEHOLDER = "Tulis pertanyaanmu"
ASK_PROMPT_SCREEN = (
    "<b>💬 Tanya Memori</b>\n"
    "Balas pesan di bawah dengan pertanyaanmu. Aku jawab dari memorimu."
)
ALL_COMMANDS_TEXT = (
    "<b>📖 Semua Perintah</b>\n"
    "/menu - menu utama\n"
    "/ask &lt;pertanyaan&gt; - tanya memori (opsional: /ask @bank ...)\n"
    "/selesai - akhiri obrolan lanjutan\n"
    "/catat &lt;isi&gt; - simpan teks sebagai catatan\n"
    "/last - 5 catatan terakhir\n"
    "/undo - hapus catatan terakhir\n"
    "/routine - lihat dan atur rutinitas (/routine baru &lt;teks&gt;)\n"
    "/tugas - tugas LMS yang belum dikumpulkan\n"
    "/jadwal [hari ini|besok|minggu|&lt;hari&gt;] - jadwal kuliah\n"
    "/materi [kata kunci] - cari materi kuliah\n"
    "/lms - status LMS (/lms sync, /lms jeda [jam], /lms lanjut)\n"
    "/matkul - pilih matkul\n"
    "/refresher - ringkasan materi + kuis\n"
    "/quiz - kuis cepat\n"
    "/jawab &lt;jawaban&gt; - jawab kuis aktif\n"
    "/status - status pipeline\n"
    "/model - status model AI\n"
    "/help - buka menu\n"
    "<i>Kirim teks, forward, voice, link, atau foto = jadi catatan.</i>"
)
CMD_DESC_MENU = "Buka menu utama"
CMD_DESC_ASK = "Tanya memorimu"
CMD_DESC_CATAT = "Simpan teks sebagai catatan"
CMD_DESC_TUGAS = "Tugas kuliah yang belum dikumpulkan"
CMD_DESC_ROUTINE = "Lihat dan atur rutinitas"
CMD_DESC_HELP = "Bantuan dan semua perintah"

# --- LMS hub (app/ui/lms_hub.py) ---
LMS_HUB_TITLE = "🎓 Kuliah / LMS"
LMS_BTN_TUGAS = "📝 Tugas"
LMS_BTN_JADWAL = "📅 Jadwal"
LMS_BTN_MATERI = "📚 Materi"
LMS_BTN_SYNC_NOW = "🔄 Sync Sekarang"
LMS_BTN_SYNC = "🔄 Sync"
LMS_BTN_SNOOZE = "🔕 Jeda Notif"
LMS_BTN_RESUME = "🔔 Lanjutkan"
LMS_BTN_SEARCH = "🔎 Cari"
LMS_BTN_TODAY = "Hari ini"
LMS_BTN_TOMORROW = "Besok"
LMS_BTN_WEEK = "Minggu"
LMS_BTN_HOURS = "{hours} jam"
LMS_HUB_SYNC_LINE = "Sync terakhir: {when} · {status}"
LMS_HUB_SYNC_NEVER = "Sync terakhir: belum pernah"
LMS_HUB_COUNTS = "📝 {tasks} tugas pending · 📚 {courses} matkul · 🗂 {materials} materi"
LMS_HUB_NOTIF_ON = "Notifikasi: aktif"
LMS_HUB_NOTIF_SNOOZED = f"Notifikasi: dijeda sampai {{when}} {TZ_LABEL}"
LMS_SYNC_RUNNING = "⏳ Sinkronisasi masih berjalan, tunggu sebentar ya."
LMS_JADWAL_EMPTY = "Belum ada jadwal. Coba sync dulu."
LMS_SNOOZE_MENU = "<b>🔕 Jeda notifikasi</b>\nMau dijeda berapa lama?"
LMS_SEARCH_PROMPT = "Mau cari materi apa? Balas pesan ini dengan kata kuncinya."
LMS_SEARCH_PLACEHOLDER = "kata kunci materi"
# --- LMS notice buttons (ln:, app/lms/notify.py and app/ui/lms_hub.py) ---
LMS_NOTICE_BTN_TUGAS = "📝 Lihat Tugas"
LMS_NOTICE_BTN_SNOOZE = "🔕 Jeda 3 Jam"
LMS_NOTICE_SNOOZE_TOAST = "🔕 Notifikasi dijeda 3 jam."
LMS_NOTICE_SNOOZE_LINE = f"🔕 Jeda sampai {{when}} {TZ_LABEL}"
LMS_NOTICE_DISABLED = "LMS belum aktif."
LMS_STATUS_FRIENDLY = {
    "ok": "ok",
    "token_error": "token ditolak",
    "network_error": "jaringan bermasalah",
    "api_error": "LMS error",
    "paused": "dijeda",
    "skipped": "dilewati",
}

# --- /ask answer (app/ui/ask_ui.py, app/telegram_format.py) ---
ASK_SOURCES_TITLE = "Sumber · {n} bank"
ASK_BTN_CONTINUE = "💬 Lanjut"
ASK_BTN_BANK = "🗂 Ganti Bank"
ASK_BTN_SAVE = "📝 Simpan jadi Catatan"
ASK_BTN_END = "✅ Selesai"
ASK_BTN_COPY = "📋 Salin Ringkas"
ASK_BTN_ALL_BANKS = "🌐 Semua bank"
ASK_FOLLOWUP_PROMPT = "💬 Mau lanjut tanya apa? Balas pesan ini dengan pertanyaanmu."
ASK_FOLLOWUP_PLACEHOLDER = "Pertanyaan lanjutan"
ASK_BANK_PICKED = "Bank: {bank}"
ASK_BANK_PICKED_ALL = "Cari di semua bank"
ASK_BANK_GONE = "Bank itu sudah nggak tersedia."
ASK_BANK_PICKER_MORE = "Menampilkan {shown} dari {total} bank. Pakai /ask @bank untuk bank lain."
ASK_BANK_PICKER_EMPTY = "Belum ada bank yang bisa dipilih."

# --- Capture confirmation and delete flow (app/ui/capture_ui.py) ---
CAPTURE_COPY_PATH = "📋 Salin Path"
CAPTURE_DELETE_ASK = "Hapus catatan ini?"
CAPTURE_UNDONE = "↩️ Dibatalkan: {path}"
CAPTURE_UNDO_STALE = "bukan catatan terbaru lagi"
CAPTURE_STALE = "Catatan itu sudah nggak ada."

# --- Study hub (app/ui/study_hub.py) ---
STUDY_HUB_TITLE = "📚 Belajar"
STUDY_HUB_SCOPE = "Matkul aktif: <b>{label}</b>"
STUDY_HUB_SCOPE_NONE = "semua matkul"
STUDY_HUB_NOTE = "Pilih mode belajar."
STUDY_BTN_REFRESHER = "📖 Refresher"
STUDY_BTN_QUIZ = "❓ Kuis"
STUDY_BTN_PICK = "🎓 Pilih Matkul"
STUDY_BTN_QUIZ_AGAIN = "➡️ Kuis Lagi"
STUDY_BTN_CHANGE = "🎓 Ganti Matkul"
STUDY_BTN_SHOW_ANSWER = "👁 Lihat Jawaban"
STUDY_PREPARING = "⏳ Menyiapkan…"
STUDY_ANSWER_REVEAL = "<b>👁 Jawaban</b>\n{answer}"

# --- Status and Model screen (app/ui/status_hub.py) ---
STATUS_HUB_TITLE = "⚙️ Status & Model"
STATUS_HUB_QUIET_OFF = "🔇 Mode Senyap: Mati"
STATUS_HUB_QUIET_ON = "🔇 Mode Senyap: Nyala"
STATUS_HUB_QUIET_NOTE = (
    "Mode Senyap: catatan yang tersimpan cukup diberi reaksi, tanpa balasan. "
    "Kegagalan tetap dibalas."
)

# --- Routines (app/routines/ui.py, app/ui/routines_screen.py) ---
ROUTINE_BTN_NEW = "➕ Baru"
ROUTINE_NEW_PROMPT_TEXT = "➕ Mau bikin rutinitas apa? Balas pesan ini dengan jadwal dan isinya."
ROUTINE_NEW_PLACEHOLDER = "contoh: ingatkan aku setiap hari jam 7..."

# --- Streaming drafts (app/ui/streaming.py) ---
STREAM_STATUS_SEARCHING = "🔎 Mencari di memori…"
STREAM_STATUS_COMPOSING = "✍️ Menyusun jawaban…"
