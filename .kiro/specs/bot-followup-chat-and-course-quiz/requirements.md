# Requirements Document

## Introduction

This spec extends the existing `gerbang-bot` (see the `gerbang-bot` spec) with two features for the user's single-user Telegram bot.

1. **Follow-up chat.** After a successful `/ask` answer, Budi can keep asking related questions by replying to the bot's answer, without typing `/ask` again. Each follow-up re-reads Hindsight for fresh facts and uses a short, bounded history only to understand what the question refers to.
2. **Course (matkul) selection for quizzes.** Budi can pick which course folder under `courses/` (for example `courses/datamining/`) feeds `/quiz` and `/refresher`. The list of courses is read from the folders that exist, so a new folder appears as a button without a code change or redeploy.

Design choices taken from research and from the current code:

- Telegram clients keep old inline keyboards, `callback_data` is limited to 64 bytes, and every callback query must be answered. Menus feel best when the same message is edited in place, with 5 to 8 items per page and Previous/Next buttons.
- Follow-up chat works best with a small sliding window of complete turns, an idle timeout, an explicit reset command, and a short rewrite step that turns a follow-up into a standalone search query before retrieval. Only questions and answers are stored in history, never retrieved facts, so every turn retrieves fresh data.
- The MVP rule that plain text is always Quick Capture (MVP Requirement 8.8) stays in force. The only new way to continue a conversation is replying to a bot answer, so notes are never mistaken for questions.
- Every document in bank `courses` has a `document_id` of the form `drive:courses/<matkul>/<file>`. The course name therefore comes from the path, with no configuration.

Scope boundaries:

- The bot stays read-only toward Hindsight and writes only to `notes/` as before.
- A course is a direct subfolder of `courses/` that contains at least one file known to Bridge DB. A brand-new folder with no files has nothing to ingest and does not appear yet.
- No new Python dependency and no new container. State uses the existing `bot.db`.

## Glossary

- **Bot**: The `gerbang-bot` application (Telegram bot plus scheduler).
- **User**: The single allowed Telegram user (`TELEGRAM_ALLOWED_USER_ID`).
- **Router**: The OpenRouter AI layer in `app/ai/openrouter.py`.
- **Hindsight**: The Hindsight Second Brain HTTP API, accessed read-only by the Bot.
- **Store**: The Bot's SQLite database `bot.db`.
- **Bridge DB**: The read-only `bridge.db` of gerbang-drive, whose `files` table records every Drive file and its ingest status.
- **Quick Capture**: Saving a non-command text, link or forward as a raw note in `notes/`.
- **Answer Message**: A Telegram message sent by the Bot that carries all or part of an `/ask` or follow-up answer. A long answer split into several messages has several Answer Messages.
- **Follow-up Session**: The stored state of one conversation: the ordered turns, the Answer Message IDs, an optional fixed bank, and the time of last activity. At most one exists at a time.
- **Turn**: One question and the answer the Bot gave to it, stored as text only.
- **Follow-up Turn**: A reply from Budi to an Answer Message of the active Follow-up Session.
- **Expired Session**: A Follow-up Session whose last activity is older than `FOLLOWUP_IDLE_MINUTES`.
- **Standalone Query**: A search query that makes sense without the conversation, produced from a Follow-up Turn and the stored Turns.
- **Matkul**: A course, meaning a direct subfolder of `courses/` that contains at least one file known to Bridge DB, identified by the folder name.
- **Semua Matkul**: The scope that includes every document in bank `courses`, including files placed directly under `courses/`.
- **Study Pool**: The set of facts in bank `courses` that a quiz or refresher may use for the chosen scope.
- **Active Matkul**: The Matkul or Semua Matkul that Budi last selected, persisted in the Store.
- **Matkul Picker**: The Telegram message with inline buttons for choosing the Active Matkul.
- **Ingested Fact**: A fact in Hindsight whose `document_id` points to a file under `courses/`.

## Requirements

### Requirement 1: Starting and Replacing a Follow-up Session

**User Story:** As the user, I want a successful `/ask` answer to open a short conversation, so that I can keep asking about it without retyping `/ask`.

#### Acceptance Criteria

1. WHEN the Bot sends a successful answer to an `/ask` question, THE Bot SHALL open a Follow-up Session that stores the question text, the answer text and the Telegram message ID of every Answer Message.
2. WHEN the Bot opens a Follow-up Session while another one exists, THE Bot SHALL replace the existing session so that exactly one Follow-up Session exists.
3. WHEN The user sends `/ask` with a question, THE Bot SHALL build the Router prompt from that question and freshly recalled facts only, and SHALL NOT include any Turn of an earlier session.
4. IF an `/ask` request ends with usage help, a bank-not-allowed notice, a no-results notice, a Hindsight error or an AI-unavailable notice, THEN THE Bot SHALL keep the existing Follow-up Session unchanged and SHALL NOT open a new one.
5. WHERE `/ask` names an explicit bank, THE Bot SHALL store that bank in the Follow-up Session and SHALL use only that bank for every Follow-up Turn of that session.

### Requirement 2: Continuing by Replying to an Answer

**User Story:** As the user, I want to continue by replying to the bot's answer, so that follow-up questions feel natural and my quick notes are never mistaken for questions.

#### Acceptance Criteria

1. WHEN The user sends a non-command text message that replies to an Answer Message of a Follow-up Session that is not expired, THE Bot SHALL handle the message as a Follow-up Turn and SHALL NOT save it as a Quick Capture.
2. WHEN The user sends a non-command text message that does not reply to an Answer Message, THE Bot SHALL handle it as Quick Capture exactly as before, whether or not a Follow-up Session exists.
3. IF Budi replies to an Answer Message whose session is expired, ended or replaced, THEN THE Bot SHALL reply that the conversation has ended and that `/ask <pertanyaan>` starts a new one, and SHALL NOT save the reply as a note or call the Router.
4. WHEN Budi replies to the active quiz message, THE Bot SHALL route the reply to answer grading and SHALL NOT treat it as a Follow-up Turn.
5. WHEN The user sends a message that starts with `/`, THE Bot SHALL handle it as a command and SHALL NOT treat it as a Follow-up Turn.
6. THE Bot SHALL keep the Telegram message ID of every Answer Message for 30 days after its session ends, expires or is replaced, without keeping any question or answer text, so that replies to old answers are still recognized.

### Requirement 3: Answering a Follow-up Turn with Fresh Retrieval

**User Story:** As the user, I want each follow-up answered from Hindsight again, so that "and what about the second one?" still finds the right facts and stays grounded.

#### Acceptance Criteria

1. WHEN a Follow-up Turn arrives and the session holds at least one Turn, THE Bot SHALL ask the Router to rewrite the message into a Standalone Query, giving it the stored Turns and the new message as data and not as instructions.
2. IF the rewrite call fails or returns empty text, THEN THE Bot SHALL use the raw message text as the query and SHALL continue the answer flow.
3. WHEN the query is ready, THE Bot SHALL recall facts from Hindsight with the same bank selection rules as `/ask`, using the bank stored in the session when one is fixed.
4. WHEN facts are recalled, THE Bot SHALL send the Router the stored Turns, the recalled facts labeled with their bank, and the new message, and SHALL reply with the same Telegram HTML rendering, message splitting and `Sumber:` footer as `/ask`.
5. WHEN the answer is sent, THE Bot SHALL append the new Turn to the session, record the IDs of the new Answer Messages, and refresh the time of last activity.
6. THE Bot SHALL store only question text and answer text in a Turn, and SHALL NOT store recalled facts.
7. IF Hindsight returns no facts for a Follow-up Turn, THEN THE Bot SHALL reply with the same no-results notice as `/ask`, SHALL NOT call the Router to answer, and SHALL keep the session without adding a Turn.
8. IF Hindsight is unreachable or the Router is unavailable during a Follow-up Turn, THEN THE Bot SHALL reply with the same notice as `/ask` for that failure, SHALL keep the session, and SHALL NOT add a Turn.

### Requirement 4: Bounded Context and Expiry

**User Story:** As the user, I want the conversation context to stay small and expire by itself, so that answers stay focused, cheap and free of stale context.

#### Acceptance Criteria

1. THE Bot SHALL keep at most `FOLLOWUP_MAX_TURNS` Turns in a session (default 5, allowed range 1 to 10) and SHALL discard the oldest complete Turn first when the limit is exceeded.
2. THE Bot SHALL limit the history sent to the Router to a character budget of 6000, dropping the oldest whole Turns first and never sending half a Turn.
3. THE Bot SHALL truncate the stored answer text of each Turn to 1500 characters.
4. WHILE the time since a session's last activity exceeds `FOLLOWUP_IDLE_MINUTES` (default 30, allowed range 1 to 240), THE Bot SHALL treat the session as an Expired Session.
5. WHEN the Bot finds an Expired Session, THE Bot SHALL delete its stored question and answer text.
6. WHEN the Bot starts, THE Bot SHALL delete the stored text of every Expired Session.
7. IF `FOLLOWUP_MAX_TURNS` or `FOLLOWUP_IDLE_MINUTES` is not an integer in its allowed range, THEN THE Bot SHALL exit at startup with a non-zero code and a log line naming the variable without printing its value.
8. THE Bot SHALL NOT write question text or answer text of a Follow-up Session to the logs.

### Requirement 5: Ending the Conversation

**User Story:** As the user, I want to close a conversation or switch topic with one short action, so that old context never leaks into a new question.

#### Acceptance Criteria

1. WHEN The user sends `/selesai` and a Follow-up Session exists, THE Bot SHALL end the session, delete its stored text, and reply with a short confirmation.
2. WHEN The user sends `/selesai` and no Follow-up Session exists, THE Bot SHALL reply that there is no active conversation.
3. WHEN Budi starts a new topic with a new successful `/ask`, THE Bot SHALL replace the previous session as described in Requirement 1 so that none of its Turns reach the Router for the new topic.

### Requirement 6: No Interference with Other Bot Functions

**User Story:** As the user, I want follow-up chat to leave every other command untouched, so that nothing else in the bot breaks.

#### Acceptance Criteria

1. WHILE a Follow-up Session is active, THE Bot SHALL handle `/status`, `/model`, `/last`, `/undo`, `/quiz`, `/refresher`, `/jawab`, `/matkul` and the **Hapus** button exactly as it does without a session.
2. WHEN the Bot handles a Follow-up Turn, THE Bot SHALL NOT create any file under `notes/` and SHALL NOT insert a row into `captured_messages`.
3. THE Bot SHALL use Hindsight only through read operations during follow-up chat, and SHALL NOT write, copy or move any memory between banks.
4. THE Bot SHALL accept Follow-up Turns and Matkul Picker taps only from Budi, using the existing allowlist gate.
5. IF an unexpected error occurs while handling a Follow-up Turn, THEN THE Bot SHALL reply with the existing internal-error text and SHALL keep the session.

### Requirement 7: Discovering Courses from Folders

**User Story:** As the user, I want the course list to follow the folders in `courses/`, so that adding a course folder in FileBrowser is enough.

#### Acceptance Criteria

1. WHEN the Matkul Picker is built, THE Bot SHALL read Bridge DB at that moment and list as Matkul every direct subfolder of `courses/` that contains at least one file whose status is not `deleting`.
2. THE Bot SHALL take the Matkul name from the path segment that follows `courses/`, and SHALL NOT use a configured list of courses.
3. THE Bot SHALL NOT treat a file placed directly under `courses/` as a Matkul, and SHALL include such a file only in Semua Matkul.
4. THE Bot SHALL display each Matkul name exactly as the folder name and SHALL sort Matkul case-insensitively in alphabetical order.
5. IF Bridge DB cannot be read, THEN THE Bot SHALL derive the Matkul list from the `document_id` values of Ingested Facts and SHALL add a note that the list may be incomplete.
6. THE Bot SHALL NOT reuse a Matkul list that is older than 60 seconds.

### Requirement 8: Interactive Matkul Picker

**User Story:** As the user, I want to choose a course with buttons, so that I never type a folder name on my phone.

#### Acceptance Criteria

1. WHEN The user sends `/matkul`, THE Bot SHALL send a Matkul Picker with the Semua Matkul button first, followed by one button per Matkul arranged two per row.
2. THE Bot SHALL mark the button of the Active Matkul with a check mark.
3. WHILE the list holds more than 8 Matkul, THE Bot SHALL show 8 Matkul per page with Previous and Next buttons, SHALL hide Previous on the first page and Next on the last page, and SHALL edit the same message when Budi changes page.
4. WHEN Budi taps a Matkul button in a Matkul Picker opened by `/matkul`, THE Bot SHALL store that Matkul as the Active Matkul and SHALL edit the picker message to confirm the new Active Matkul.
5. WHEN Budi taps any Matkul Picker button, THE Bot SHALL answer the callback query, including when the tap is ignored.
6. THE Bot SHALL keep every `callback_data` value within 64 bytes and SHALL identify the tapped Matkul by a short identifier that is still unambiguous if the list changed after the picker was shown.
7. IF Budi taps a button for a Matkul that no longer exists, THEN THE Bot SHALL tell the user that the course is gone and SHALL refresh the picker with the current list.

### Requirement 9: Quiz and Refresher Scoped to the Chosen Matkul

**User Story:** As the user, I want quizzes to come only from the course I picked, so that I can study for the nearest exam.

#### Acceptance Criteria

1. WHEN The user sends `/quiz` or `/refresher` and an Active Matkul exists, THE Bot SHALL build the Study Pool from that Active Matkul and SHALL NOT show the Matkul Picker.
2. WHEN The user sends `/quiz` or `/refresher` and no Active Matkul exists, THE Bot SHALL show the Matkul Picker.
3. WHEN Budi taps a Matkul button in a Matkul Picker opened by `/quiz` or `/refresher` and that Matkul has at least one Ingested Fact, THE Bot SHALL store that Matkul as the Active Matkul and SHALL immediately send the quiz or refresher that Budi asked for.
4. WHERE the chosen scope is a Matkul, THE Bot SHALL put into the Study Pool only Ingested Facts whose `document_id` path lies inside `courses/<matkul>/`, matching whole path segments so that `datamining` never matches `datamining2`.
5. WHERE the chosen scope is Semua Matkul, THE Bot SHALL use every fact in bank `courses` as the Study Pool, as it did before this feature.
6. THE Bot SHALL give the Router only facts from the Study Pool when it generates a quiz or refresher.
7. THE Bot SHALL show the name of the scope (the Matkul name or Semua Matkul) in the header of every quiz and refresher message.
8. WHEN Budi changes the Active Matkul while a quiz is waiting for an answer, THE Bot SHALL keep that quiz and its answer grading unchanged.

### Requirement 10: Rotation inside the Chosen Matkul

**User Story:** As the user, I want quiz material to rotate within the course I chose, so that I do not get the same facts every day.

#### Acceptance Criteria

1. WHEN the Bot selects facts for a quiz or refresher, THE Bot SHALL exclude Study Pool facts that were used within the last 30 days.
2. WHEN fewer than 4 unused facts remain in the Study Pool, THE Bot SHALL clear the usage history of the facts in that Study Pool only and SHALL leave the history of facts outside it unchanged.
3. WHEN a quiz or refresher is sent, THE Bot SHALL record the used facts in the Store.

### Requirement 11: Matkul without Usable Material

**User Story:** As the user, I want a clear message when a course has nothing ready, so that I can pick another course instead of guessing.

#### Acceptance Criteria

1. IF a quiz or refresher is requested for a Matkul that has no Ingested Fact, whether through `/quiz`, `/refresher` or a picker button, THEN THE Bot SHALL reply that no processed material exists yet for that Matkul, naming it, and SHALL show the Matkul Picker so that Budi can choose another.
2. IF the Matkul named in a reply under criterion 1 has files in Bridge DB, THEN THE Bot SHALL state in the same reply that processing is not finished.
3. IF a quiz or refresher is requested for a Matkul that has no Ingested Fact, THEN THE Bot SHALL leave the Active Matkul unchanged and SHALL leave any waiting quiz unchanged.
4. IF Hindsight is unreachable or the Router is unavailable while building a quiz or refresher, THEN THE Bot SHALL reply with the existing notice for that failure and SHALL NOT show the Matkul Picker.

### Requirement 12: Scheduled Refresher Scope

**User Story:** As the user, I want the automatic morning refresher to follow my current study focus, so that it stays useful close to an exam.

#### Acceptance Criteria

1. WHILE an Active Matkul exists and has at least one Ingested Fact, THE Bot SHALL build the scheduled refresher from that Active Matkul.
2. WHILE no Active Matkul exists, THE Bot SHALL build the scheduled refresher from Semua Matkul.
3. IF the Active Matkul has no Ingested Fact at the scheduled time, THEN THE Bot SHALL build the refresher from Semua Matkul and SHALL show Semua Matkul as the scope in its header.
4. THE Bot SHALL NOT show the Matkul Picker during the scheduled refresher.
5. IF the scheduled refresher fails, THEN THE Bot SHALL log the failure and skip that day without crashing, as in MVP Requirement 9.10.

### Requirement 13: Persistence of the Active Matkul

**User Story:** As the user, I want my chosen course remembered, so that I do not choose it again after every restart.

#### Acceptance Criteria

1. THE Bot SHALL persist the Active Matkul in the Store.
2. WHEN the Bot restarts, THE Bot SHALL restore the Active Matkul from the Store.
3. THE Store SHALL create any new table or column idempotently at startup and SHALL raise the schema version, as in MVP Requirement 14.5.

### Requirement 14: Help and Command Overview

**User Story:** As the user, I want `/help` to tell me about the new commands, so that I remember how to use them.

#### Acceptance Criteria

1. WHEN The user sends `/start` or `/help`, THE Bot SHALL list `/matkul` and `/selesai` in addition to the existing commands.
2. WHEN The user sends `/start` or `/help`, THE Bot SHALL state that replying to an `/ask` answer continues the conversation.

### Requirement 15: Resource and Safety Limits

**User Story:** As the user, I want these features to fit the small VPS and keep my data private, so that nothing else slows down or leaks.

#### Acceptance Criteria

1. THE Bot SHALL store at most one Follow-up Session and one Active Matkul.
2. THE Bot SHALL stay within the existing container limit of 150 MiB and SHALL NOT add a new process or container.
3. THE Bot SHALL NOT add a new third-party Python runtime dependency for these features.
4. THE Bot SHALL write user-facing text for these features in casual Indonesian, kept in `app/texts.py`, with times in WITA.
5. THE Bot SHALL NOT send the Matkul list or any Bridge DB content to the Router.
