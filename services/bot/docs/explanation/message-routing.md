# Message routing

Every message goes to exactly one route, checked in this order:

1. Text that starts with `/` is a command.
2. A reply to the active quiz message is a quiz answer.
3. A reply to a routine edit prompt is routine input.
4. A reply to an `/ask` answer is a follow-up.
5. Personal agent on: plain text that is not a forward, not URL-only and not a reply to another message goes to the agent, even while a conversation (session) is active. A photo or image file that is not a reply goes to the agent too.
6. Agent off: plain text sent while a conversation (session) is active is a follow-up.
7. Anything else (text with no active session, caption, voice, audio, photo) is saved as a note.

Documents with the agent on (`DOCUMENT_SUBMIT` and `DOCUMENT_FILE` in `app/routing.py`):

| Message | Route |
|---|---|
| Document with a submit caption (`kumpul`, `submit`, ...) | Agent, LMS submit flow with the usual confirmation card (unchanged) |
| Non-image document with a Drive caption (`up ke drive`, `simpan ke drive`, ...) | Agent, `drive_upload` |
| Non-image document with any other caption (`tolong rangkum ini`, a typo, ...) | Agent, caption plus a snippet of the file; remembered for a later "simpan ke Drive". With the agent off, or for a reply or forward, the caption is saved as a note as before |
| Non-image document without a caption | Agent, only remembered (nothing is saved or uploaded) for a later "simpan ke Drive" |
| Image document or photo | Agent (vision), as before; also remembered |
| Any text while this chat has a live attachment (younger than `ATTACHMENT_TTL_MINUTES`) | Agent, with a short data list (one numbered row per attachment: name, size, type, age, saved state) and `drive_upload` ready, so typos like "aplaod" or "file me tadi" still work. The file snippet is added only for upload phrases or when the text mentions the file. Each row shows "sudah disimpan ke <path>" after a save and is dropped on expiry or `/baru` |

While a session is active (agent off), voice notes, audio, photos, forwards and messages that contain only URLs are still saved as notes. A caption on a media message is never treated as a question. To save plain text as a note during a session, use `/catat <isi>`. Commands such as `/status`, `/last`, `/undo`, `/quiz`, `/routine` and `/catat` work the same with or without a session.

A session starts with a successful `/ask`. It ends with `/selesai`, with a new `/ask`, or after `FOLLOWUP_IDLE_MINUTES` of inactivity (default 15). The idle time counts from the last answered question, not from captures, commands, routine results or button taps. When a session ends by idle timeout, the bot sends one short line and removes the buttons.
