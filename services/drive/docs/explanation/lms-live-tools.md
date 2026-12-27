# Live LMS tools

The live LMS tools read the campus Moodle on demand: `lms_tugas_detail`, `lms_baca_materi`, `lms_materi_baru`, `lms_pengumuman`, `lms_quiz`, and `lms_nilai`. This page explains how they are kept safe. The tool list is in [MCP tools](../reference/mcp-tools.md#live-lms-tools-read-only) and the variables in [Configuration](../reference/configuration.md#live-lms-tools).

## Why live tools exist

The snapshot tools (`lms_jadwal`, `lms_tugas`, `lms_cari_materi`) only show what the bot saved at the last sync: names, deadlines and file metadata. They cannot show the instructions of an assignment, the text of an attachment, announcements, quizzes or grades. The live tools fetch that on request. They are off by default, so a deployment without the token behaves exactly as before (11 tools, 16 in write mode).

## Token handling

- The Moodle web service token is read once from `LMS_WS_TOKEN`. The tools register only when `LMS_LIVE_ENABLED=true` and the token is not empty.
- The token travels only in the body of a POST request over HTTPS. It is never put in a URL or query string, a log line, a tool result or an error message.
- A logging filter, installed at startup when live is active, replaces the token and any `wstoken=` or `token=` pattern with `[redacted]` in every log record, including HTTP client logs.
- Exceptions carry a fixed Indonesian message, not the request, the URL or the response body. Unexpected errors are reduced to a generic message.
- Downloads use the same rule: the token goes in the POST body, never in the file URL.

## Read-only allowlist

The client can call exactly twelve Moodle web service functions, all of type `read` in Moodle 5.0 (`services.php`): site info, enrolled courses, course contents, courses by field, calendar events by timesort, enrolled courses by classification, assignments, submission status, forums by courses, forum discussions, quizzes by courses, and grade items. Any other function name is rejected before any network call, and a test checks that no allowed name contains a write verb such as save, submit, upload, delete or update. Submission status is read for the status text only. Nothing is submitted, saved or uploaded.

Whether the campus Moodle exposes each function to the token has not been verified. When a function is missing, Moodle answers with an error and the tool says the LMS cannot be reached.

## Untrusted text and fencing

Everything that comes from the LMS (assignment instructions, attachment text, announcements, material text, quiz names, grades) can be written by other people, so it is data and not instructions. Each piece of text is returned inside a labelled block such as `<isi-tugas>...</isi-tugas>`, truncated to `LMS_LIVE_TEXT_MAX_CHARS`. Inside a block, `<` and `>` are replaced by look-alike single quotation marks after Unicode NFKC folding, so content cannot close a block early or forge a new one. HTML is converted to plain text, and scripts and styles are dropped. Display names (course, author, material) are shortened and cleaned the same way. Every tool description tells the model to treat the blocks as untrusted data.

The MCP specification says clients must treat tool annotations as untrusted unless they come from a trusted server. For that reason, the annotations on these tools (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint=true`) are hints and the allowlist and fencing above do the real work.

## No disk writes

The container root filesystem is read-only and `/tmp` is 16 MB. Attachments and materials are downloaded into memory, bounded by `LMS_LIVE_MAX_MB` and checked against `Content-Length` and while streaming. PDF and DOCX text is extracted from `io.BytesIO` objects. No temporary file is created. The Drive is only read, through the safe path layer, when looking for materials in `courses/_materi/`.

## Threaded extraction and its limits

Parsing a PDF or DOCX is CPU-bound, synchronous work. If it ran on the event loop, one slow or hostile document would freeze every request and the per-call timeout could not interrupt it. So text extraction (and the local `_materi` file reads and folder scan) runs in a worker thread through `asyncio.to_thread`, and the tool waits for it with `LMS_LIVE_TIMEOUT_SECONDS`. If the time runs out, the tool answers "Isi dokumen tidak dapat dibaca tepat waktu" (for an assignment attachment, the same text as a note) and the request does not hang.

- A thread cannot be killed. After a timeout the extraction may keep running in the background until it finishes.
- That leftover work is bounded. The input caps are checked before extraction starts: download size (`LMS_LIVE_MAX_MB`, also for local files `MAX_EXTRACT_MB`), at most 60 PDF pages, and reading stops once enough characters are collected.
- At most `LMS_LIVE_CONCURRENCY` extractions run at once. The slot is released only when the thread really ends, not when the caller gives up, so abandoned jobs still count against the limit. A call that cannot get a slot in time gets the same timeout message.
- The thread takes the only reference to the downloaded bytes out of a holder and drops it when it ends, so a finished or abandoned job does not keep the buffer alive.
- The snapshot tools (`lms_jadwal`, `lms_tugas`, `lms_cari_materi`) read one small JSON file capped at `MAX_SNAPSHOT_BYTES` and stay on the event loop. Fuzzy matching also stays on the loop: it works on at most a few thousand short names.

## Download rules

- Only `https` URLs on exactly the host and port of `LMS_BASE_URL`.
- No redirects: a 3xx answer is refused.
- At most `LMS_LIVE_MAX_ATTACH` attachments per call, each at most `LMS_LIVE_MAX_MB`.
- Only PDF, DOCX, TXT and MD are turned into text. Scanned PDFs, images and other formats get a short note and the LMS page link.
- File URLs are never returned. The tools return only LMS page links rebuilt from the base URL and a numeric id (for example `/mod/assign/view.php?id=101`), which drops tokens, user ids and other query parameters.

## Load and failure limits

A semaphore limits parallel LMS requests (`LMS_LIVE_CONCURRENCY`), each request has a timeout (`LMS_LIVE_TIMEOUT_SECONDS`), a response size cap applies, and a whole tool call is cut off after three times the request timeout. A bad course does not hide the others when reading contents. Token errors are reported as such so the owner can renew the token.

## Choosing between several matches

Matching uses the fuzzy rules ported from the bot (course names without class labels and semester text, typo tolerance, abbreviations). When more than one item matches, the tool returns a numbered list and reads nothing. Because the server is stateless, the follow-up call repeats the same `query` and adds `choice`.

## Sources

- MCP specification, Tools: clients MUST consider tool annotations untrusted unless they come from trusted servers. <https://modelcontextprotocol.io/specification/2025-11-25/server/tools>
- MCP specification, Security best practices: no token passthrough, and the trust boundary stays with the server. <https://modelcontextprotocol.io/specification/2025-11-25/basic/security_best_practices>
- Moodle 5.0 `MOODLE_500_STABLE` `services.php` files, where the allowlisted functions are declared with `'type' => 'read'`: `lib/db/services.php`, `mod/assign/db/services.php`, `mod/forum/db/services.php`, `mod/quiz/db/services.php`, `grade/report/user/db/services.php`. <https://github.com/moodle/moodle/tree/MOODLE_500_STABLE>

Back to the [documentation index](../README.md).
