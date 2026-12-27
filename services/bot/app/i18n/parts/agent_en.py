"""English agent strings (catalog `en`, namespace `agent`)."""
from __future__ import annotations

# Errors
AGENT_BUSY = "The AI is at capacity, please try again in a moment."
AGENT_ACTION_NOTE = "Note: this already succeeded earlier, {action}"
AGENT_TIMEOUT = "That took too long, try again or split it into smaller requests."

# Status lines shown while the agent works
STATUS_THINKING = "🧠 Thinking…"
STATUS_MEMORY = "🔎 Searching memory…"
STATUS_LMS = "🎓 Checking the LMS…"
STATUS_FILES = "🗂 Searching files…"
STATUS_ROUTINE = "⏰ Setting up the routine…"

# Button labels
BTN_SAVE_MEMORY = "📝 Save to Memory"
BTN_SAVE_NOTE = "💾 Save to Second Brain"
BTN_OPEN_LMS = "🎓 Open LMS Hub"
BTN_MANAGE_ROUTINE = "⏰ Manage Routines"
BTN_NEW_CHAT = "🆕 New Chat"
BTN_CONFIRM = "Yes, continue"
BTN_CONFIRM_SUBMIT = "Yes, submit to LMS"
BTN_CANCEL = "Cancel"

# Confirmation and result texts
CONFIRM_TITLE = "Please confirm first:"
CONFIRM_PROMPT = "Continue with this action?"
CONFIRM_CANCELLED = "Cancelled."
CONFIRM_EXPIRED = "The confirmation has expired, please ask again."
CONFIRM_UNKNOWN = "Unknown or already used confirmation."
CONFIRM_DONE = "Done."
CONFIRM_CONTEXT_USER = "(The user approved the requested action)"
CONFIRM_CANCEL_CONTEXT_USER = "(The user cancelled the requested action)"
CONFIRM_CANCEL_CONTEXT = "The user cancelled that action; it was not run."
CONFIRM_WAITING_CONTEXT = "Waiting for user confirmation (Approve or Cancel); the action has not run."
CONFIRM_PENDING_RESULT = "waiting for user confirmation"
CONFIRM_SKIPPED_RESULT = "cancelled, waiting for confirmation"
NEW_CHAT_STARTED = "New chat started."

# Routine runs
QUIET_NOTICE = "Nothing to report."

# Limit-stop notes
LIMIT_SUMMARY_HINT = "summarize what you have and say what is not finished"
LIMIT_STEPS_NOTE = "Step limit reached, this is what was gathered."
LIMIT_TOOLS_NOTE = "Tool usage limit reached, this is what was gathered."
LIMIT_TIME_NOTE = "Time limit reached, this is what was gathered."
LIMIT_FIXED_MESSAGE = (
    "I reached the work limit for this request. "
    "Try splitting it into smaller requests."
)

# Routine tools
ROUTINE_TOOL_NOT_FOUND = "Error: routine not found"
ROUTINE_TOOL_LIMIT = "Error: the limit of 20 routines was reached"
ROUTINE_TOOL_PAST = "Error: the time has already passed"
ROUTINE_TOOL_BUSY = "Already running."
ROUTINE_TOOL_RUN_STARTED = "Started now, the result is sent to the chat."
ROUTINE_TOOL_EMPTY = "No routines yet."
ROUTINE_TOOL_UNAVAILABLE = "Error: the routines feature is not ready"
ROUTINE_TOOL_NOTHING_TO_UPDATE = "Error: nothing to change, provide name, schedule, or prompt"
ROUTINE_TOOL_RESUME_PAST = (
    "Error: routine #{id} cannot be resumed because its time has passed. "
    "Change its schedule first with routine_update."
)
ROUTINE_TOOL_DONE = "Error: routine #{id} is finished, change its schedule to activate it again"
ROUTINE_RULE_EXPLANATIONS = {
    "name": "name must be 1 to 60 characters",
    "purpose": "prompt is required and at most 1000 characters",
    "kind": "kind must be agent or reminder",
    "scope": "scope is not valid for this kind",
    "schedule_kind": "schedule.type must be once, daily, or weekly",
    "timezone": "schedule.timezone is not a known IANA time zone",
    "weekdays": "schedule.weekdays is required for weekly (numbers 1 to 7, Monday = 1) and not allowed for other kinds",
    "date": "schedule.date (YYYY-MM-DD) is required for once and not allowed for other kinds",
}

# Telegram handlers
EMPTY_ANSWER = "I don't have an answer for that yet, try asking another way."
IMAGE_DEFAULT_PROMPT = "What is in this image? Describe it briefly."
IMAGE_CONTEXT_TAG = "[image]"
IMAGE_UNSUPPORTED = "I can't read this image type yet. Send a JPG, PNG, or WebP."
IMAGE_TOO_BIG = "The image is too large, send a smaller one."
IMAGE_DOWNLOAD_FAILED = "The image could not be downloaded, try sending it again."
IMAGE_UNAVAILABLE = "I can't read images right now, try again later."
SAVE_DONE = "Saved."
SAVE_ALREADY = "Already saved."
SAVE_STALE = "This button is no longer valid."
SAVE_FAILED = "Saving failed, please try again."
SAVE_PATH_LINE = "<code>{path}</code>"
DOC_TOO_BIG = "The file is larger than 20 MB, the bot cannot fetch it. Send a smaller one."
DOC_ROW_TAG = "Received file:"
DOC_RECEIVED = (
    "I received file {name} ({size}). Say \"save to Drive\" if you want it "
    "saved, or ask about its content."
)

# Confirmed Drive action results (app/agent/confirm_format.py)
REASON_PROTECTED = "that path is protected and cannot be changed through the bot"
REASON_NOT_EMPTY = "the folder is not empty (only empty folders can be deleted)"
REASON_NOT_FOUND = "the file or folder was not found"
REASON_EXISTS = "a file or folder with that name already exists"
REASON_READ_ONLY = "Drive is mounted read-only, so it cannot be changed"
REASON_WRITE_OFF = "Drive write mode is off"
REASON_TOO_LARGE = "it is too large"
REASON_OVER_LIMIT = "it is over the size limit"
REASON_NOT_ALLOWED = "that file type may not be written"
REASON_PERMISSION = "permission denied"
REASON_TIMEOUT = "timed out"
REASON_UNKNOWN = "an error occurred"
ACTION_DELETE = "deleting"
ACTION_MOVE = "moving"
ACTION_WRITE = "saving the file"
ACTION_APPEND = "appending text to"
ACTION_CREATE_FOLDER = "creating the folder"
FAILED_PATH = "Failed {action} {path}: {reason}."
FAILED_ACTION = "Failed {action}: {reason}."
FAILED_GENERIC = "Failed to run the action: {reason}."
DONE_FOLDER_DELETED = "Done, folder {path} was deleted from Drive."
DONE_FILE_DELETED = "Done, file {path}{tail} was deleted from Drive."
DONE_PATH_DELETED = "Done, {path} was deleted from Drive."
DONE_PATH_MOVED = "Done, {path} was moved."
DONE_RENAMED = "Done, {src} was renamed to {name}."
DONE_MOVED = "Done, {src} was moved to {dst}."
FOLDER_EXISTS = "Folder {path} already exists, nothing was changed."
DONE_FOLDER_CREATED = "Done, folder {path} was created."
DONE_APPENDED = "Done, text was appended to {path}."
DONE_FILE_UPDATED = "Done, file {path} was updated in Drive."
DONE_FILE_CREATED = "Done, file {path} was created in Drive."
