"""Shared English UI strings (catalog `en`, namespace `ui`).

Keep each label within the limits enforced by ``app.ui.kit`` (20 characters, 24 when
alone in a row).
"""

from app.tz import TZ_LABEL

# --- Navigation labels ---
BACK = "« Back"
MENU = "🏠 Menu"
REFRESH = "🔄 Refresh"

# --- Common action labels ---
CANCEL = "Cancel"
YES_DELETE = "Yes, delete"
DELETE = "🗑 Delete"
UNDO = "↩ Undo"
LAST_FIVE = "📋 Last 5"

# --- Short notices (toasts and one-line replies) ---
STALE_BUTTON = "That button has expired."
PROMPT_EXPIRED = "That request has expired. Start again from /menu."
UNKNOWN_BUTTON = "Unknown button. Open /menu."
BUTTON_ERROR = "Could not open that screen. Please try again."

# --- Home_Card and command menu ---
HOME_TEXT = "<b>🧠 Recall</b>\nYour second brain: capture, ask, learn."
HOME_ASK = "💬 Ask Memory"
HOME_LAST = "📝 Last 5 Notes"
HOME_LMS = "🎓 Study / LMS"
HOME_ROUTINES = "⏰ Routines"
HOME_STUDY = "📚 Study"
HOME_STATUS = "⚙ Status & Model"
HOME_ALL_COMMANDS = "📖 All Commands"
UNKNOWN_COMMAND_HINT = "Unknown command. Open /menu."
ASK_PROMPT_TEXT = "💬 What do you want to ask? Reply to this message with your question."
ASK_PROMPT_PLACEHOLDER = "Write your question"
ASK_PROMPT_SCREEN = (
    "<b>💬 Ask Memory</b>\n"
    "Reply to the message below with your question. I answer from your memory."
)
ALL_COMMANDS_TEXT = (
    "<b>📖 All Commands</b>\n"
    "/menu - main menu\n"
    "/ask &lt;question&gt; - ask memory (optional: /ask @bank ...)\n"
    "/selesai - end the follow-up chat\n"
    "/catat &lt;text&gt; - save text as a note\n"
    "/last - the 5 latest notes\n"
    "/undo - delete the latest note\n"
    "/routine - view and manage routines (/routine baru &lt;text&gt;)\n"
    "/tugas - LMS assignments not yet submitted\n"
    "/jadwal [hari ini|besok|minggu|&lt;day&gt;] - class schedule\n"
    "/materi [keyword] - search course material\n"
    "/lms - LMS status (/lms sync, /lms jeda [hours], /lms lanjut)\n"
    "/matkul - pick a course\n"
    "/refresher - material summary + quiz\n"
    "/quiz - quick quiz\n"
    "/jawab &lt;answer&gt; - answer the active quiz\n"
    "/status - pipeline status\n"
    "/model - AI model status\n"
    "/help - open the menu\n"
    "<i>Send text, forwards, voice, links, or photos = saved as notes.</i>"
)
CMD_DESC_MENU = "Open the main menu"
CMD_DESC_ASK = "Ask your memory"
CMD_DESC_CATAT = "Save text as a note"
CMD_DESC_TUGAS = "Assignments not yet submitted"
CMD_DESC_ROUTINE = "View and manage routines"
CMD_DESC_HELP = "Help and all commands"

# --- LMS hub ---
LMS_HUB_TITLE = "🎓 Study / LMS"
LMS_BTN_TUGAS = "📝 Assignments"
LMS_BTN_JADWAL = "📅 Schedule"
LMS_BTN_MATERI = "📚 Material"
LMS_BTN_SYNC_NOW = "🔄 Sync Now"
LMS_BTN_SYNC = "🔄 Sync"
LMS_BTN_SNOOZE = "🔕 Snooze"
LMS_BTN_RESUME = "🔔 Resume"
LMS_BTN_SEARCH = "🔎 Search"
LMS_BTN_TODAY = "Today"
LMS_BTN_TOMORROW = "Tomorrow"
LMS_BTN_WEEK = "Week"
LMS_BTN_HOURS = "{hours} h"
LMS_HUB_SYNC_LINE = "Last sync: {when} · {status}"
LMS_HUB_SYNC_NEVER = "Last sync: never"
LMS_HUB_COUNTS = "📝 {tasks} pending assignments · 📚 {courses} courses · 🗂 {materials} materials"
LMS_HUB_NOTIF_ON = "Notifications: on"
LMS_HUB_NOTIF_SNOOZED = f"Notifications: paused until {{when}} {TZ_LABEL}"
LMS_SYNC_RUNNING = "⏳ Sync is still running, please wait a moment."
LMS_JADWAL_EMPTY = "No schedule yet. Try a sync first."
LMS_SNOOZE_MENU = "<b>🔕 Snooze notifications</b>\nFor how long?"
LMS_SEARCH_PROMPT = "What material do you want to find? Reply to this message with a keyword."
LMS_SEARCH_PLACEHOLDER = "material keyword"
# --- LMS notice buttons ---
LMS_NOTICE_BTN_TUGAS = "📝 View Assignments"
LMS_NOTICE_BTN_SNOOZE = "🔕 Snooze 3 h"
LMS_NOTICE_SNOOZE_TOAST = "🔕 Notifications paused for 3 hours."
LMS_NOTICE_SNOOZE_LINE = f"🔕 Paused until {{when}} {TZ_LABEL}"
LMS_NOTICE_DISABLED = "The LMS is not enabled."
LMS_STATUS_FRIENDLY = {
    "ok": "ok",
    "token_error": "token rejected",
    "network_error": "network problem",
    "api_error": "LMS error",
    "paused": "paused",
    "skipped": "skipped",
}

# --- /ask answer ---
ASK_SOURCES_TITLE = "Sources · {n} banks"
ASK_BTN_CONTINUE = "💬 Continue"
ASK_BTN_BANK = "🗂 Change Bank"
ASK_BTN_SAVE = "📝 Save as Note"
ASK_BTN_END = "✅ Done"
ASK_BTN_COPY = "📋 Copy Summary"
ASK_BTN_ALL_BANKS = "🌐 All banks"
ASK_FOLLOWUP_PROMPT = "💬 What do you want to ask next? Reply to this message with your question."
ASK_FOLLOWUP_PLACEHOLDER = "Follow-up question"
ASK_BANK_PICKED = "Bank: {bank}"
ASK_BANK_PICKED_ALL = "Searching all banks"
ASK_BANK_GONE = "That bank is no longer available."
ASK_BANK_PICKER_MORE = "Showing {shown} of {total} banks. Use /ask @bank for others."
ASK_BANK_PICKER_EMPTY = "No banks to choose from yet."

# --- Capture confirmation and delete flow ---
CAPTURE_COPY_PATH = "📋 Copy Path"
CAPTURE_DELETE_ASK = "Delete this note?"
CAPTURE_UNDONE = "↩ Undone: {path}"
CAPTURE_UNDO_STALE = "no longer the latest note"
CAPTURE_STALE = "That note no longer exists."

# --- Study hub ---
STUDY_HUB_TITLE = "📚 Study"
STUDY_HUB_SCOPE = "Active course: <b>{label}</b>"
STUDY_HUB_SCOPE_NONE = "all courses"
STUDY_HUB_NOTE = "Choose a study mode."
STUDY_BTN_REFRESHER = "📖 Refresher"
STUDY_BTN_QUIZ = "❓ Quiz"
STUDY_BTN_PICK = "🎓 Pick Course"
STUDY_BTN_QUIZ_AGAIN = "➡ Another Quiz"
STUDY_BTN_CHANGE = "🎓 Change Course"
STUDY_BTN_SHOW_ANSWER = "👁 Show Answer"
STUDY_PREPARING = "⏳ Preparing…"
STUDY_ANSWER_REVEAL = "<b>👁 Answer</b>\n{answer}"

# --- Status and Model screen ---
STATUS_HUB_TITLE = "⚙ Status & Model"
STATUS_HUB_QUIET_OFF = "🔇 Quiet Mode: Off"
STATUS_HUB_QUIET_ON = "🔇 Quiet Mode: On"
STATUS_HUB_QUIET_NOTE = (
    "Quiet Mode: saved notes only get a reaction, no reply. "
    "Failures are still answered."
)

# --- Routines ---
ROUTINE_BTN_NEW = "➕ New"
ROUTINE_NEW_PROMPT_TEXT = "➕ What routine do you want to create? Reply to this message with the schedule and content."
ROUTINE_NEW_PLACEHOLDER = "example: remind me every day at 7..."

# --- Streaming drafts ---
STREAM_STATUS_SEARCHING = "🔎 Searching memory…"
STREAM_STATUS_COMPOSING = "✍ Writing the answer…"
