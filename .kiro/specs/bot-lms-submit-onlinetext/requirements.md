# Requirements: LMS file submit to assignments with online text

## Problem
Submitting 2 PDFs to the Entrepreneur assignment "SOAL UAS" (26/12/2026 15.04 WITA, file and online text both enabled, max 20 files) failed with "Error writing to database" and the submission stayed empty.

## Requirements
1. Saving a file submission to an assignment with online text enabled (`text_enabled`) also sends a valid `onlinetext_editor` (empty text when the user sends none).
2. A file-only assignment keeps the exact payload `{"files_filemanager": <itemid>}`.
3. Existing online text is never erased by a file submission.
4. Text-only submission is unchanged.
5. The tool result and the session action trace name the failed step: `unggah_draft`, `simpan_pengumpulan`, `kirim_final` or `verifikasi_status`. No tokens, URLs or file contents.
6. Success is only claimed when `mod_assign_get_submission_status` confirms the files (and the kept text). Any save warning means not confirmed.
7. No assignment settings change, no new LMS function, no token, message body or file content in logs.
8. The confirmation card flow is untouched.
