"""English messages of the Drive send tool (catalog `en`, namespace `drive`)."""
from __future__ import annotations

DRIVE_OFF = "Sending files from Drive is not enabled (DRIVE_ROOT_DIR is empty or not mounted)."

PATH_INVALID = (
    "Invalid path. Use a path relative to the Drive root, without '..', "
    "without a leading '/', and without a drive letter, backslash, or colon."
)

PROTECTED_AREA = "This file is in an area that cannot be sent."

NOT_FOUND = "Not found: {path}"

NOT_A_FILE = "{path} is not a file."

TOO_LARGE_SEND = (
    "File {path} is {size}, over the send limit of {limit}. "
    "The file stays in Drive: {where}."
)

TELEGRAM_FAILED = "Sending the file to Telegram failed. The file was not sent."

SENT = "Sent: {name} ({size})."

CLOSE_MATCHES = "No exact match. Did you mean:\n{items}"
