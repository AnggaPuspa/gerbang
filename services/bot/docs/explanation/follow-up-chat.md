# Follow-up chat

After a successful `/ask`, reply (Telegram "Reply") to any part of the answer to ask a related question without typing `/ask` again.

- Each follow-up is rewritten into a standalone search query, recalled from Hindsight again, and answered from fresh facts. Earlier questions and answers are used only to understand what the follow-up refers to.
- While a conversation is open, plain text is treated as a follow-up. Use `/catat <isi>` to save a note instead. Without an open conversation, plain text is saved as a note.
- `/selesai` ends the conversation and deletes its stored text. A new successful `/ask` also replaces it, so old context never reaches the new topic. If you reply to an answer of an ended conversation, the reply reopens the conversation from that answer when its text is still available. Otherwise the bot suggests `/catat <isi>`.
- A conversation expires after `FOLLOWUP_IDLE_MINUTES` of inactivity (default 15, range 1-240). Expired text is deleted. A deployment that already sets `FOLLOWUP_IDLE_MINUTES=30` keeps 30 until you edit it.
- `FOLLOWUP_MAX_TURNS` (default 5, range 1-10) is how many recent question/answer pairs are kept. The history sent to the model is also capped at 6000 characters, and each stored answer at 1500.
- An invalid `FOLLOWUP_*` value makes the bot exit at startup with a log line naming the variable (the value is never printed).
- Only one conversation exists at a time. Follow-ups never write notes or touch Hindsight.
