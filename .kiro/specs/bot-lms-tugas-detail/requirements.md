# Requirements: lms_tugas_detail

## Introduction

The user asks "buka soal tugasnya" or "apa soal UAS Entrepreneur?" and the agent must answer from the real assignment, not from the one-line list in `lms.db`. The agent tool `lms_tugas_detail` reads one assignment live from Moodle: full instructions, submission status and attachments.

## Requirements

1. **One assignment, live.** The tool takes `query` (keywords) or `choice` (number from the last numbered list), plus optional `lampiran` and `simpan_ke_drive`. It reads `mod_assign_get_assignments` and `mod_assign_get_submission_status` through the existing token REST client. Both functions are already in the client allowlist. No new Moodle function is allowed.
2. **Numbered choice.** More than one match returns a numbered list and reads nothing. The next call with `choice` reads the chosen assignment. A stale or invalid choice gets an honest message.
3. **Attachments.** PDF, DOCX and TXT are read locally. Scanned PDFs and images go through the Media Perception Worker. At most `LMS_TUGAS_DETAIL_MAX_ATTACH` (default 3, 1-5) attachments per call. `lampiran` selects one by number or part of its name. Unread attachments are listed.
4. **Caps.** `LMS_TUGAS_DETAIL_TEXT_MAX_CHARS` (default 6000, 500-20000) limits the text given to the model. `LMS_TUGAS_DETAIL_MAX_MB` (default 8, 1-20) limits one attachment held in memory; the effective cap is the smaller of it and `LMS_ONDEMAND_MAX_MB`. The bot stays under 150 MiB.
5. **Untrusted text.** Instructions and attachment text are fenced as `<isi-tugas>` and `<isi-lampiran>`, neutralized, and described to the model as data. Names have no angle brackets.
6. **Honest failures.** An empty page, no attachment, a download failure, a rejected token or an unreachable LMS each give a plain Indonesian message. The model must not invent questions. A failed status call only drops the status line.
7. **Optional save.** `simpan_ke_drive=true` (only when the user wants the original file) saves the attachment to `courses/_materi/<matkul slug>/soal/` through the existing uploader and adds the preview button. Files are never overwritten. Risk is READ, and WRITE per call when `simpan_ke_drive` is true.
8. **Guard.** A claim such as "tersimpan di Drive" is backed only by a successful call that saved. A read-only call must not back it.
9. **Routing.** The words in "buka soal tugasnya", "apa soal UAS X" and "instruksi" open the `lms` group. "soal" alone must not, because it also means "about" ("putuskan soal login").
10. **Privacy.** Instruction and attachment text go to the LLM provider (images to the media provider). The token travels only in the POST body and is never logged. Content, names and URLs are not logged.
11. **Routines.** No attachment saving from routines.
12. **Docs and tests.** README, `.env.example`, this spec, unit tests, router, guard and prompt tests, and three offline eval scenarios. The full suite passes.
