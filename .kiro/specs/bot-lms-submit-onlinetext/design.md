# Design: LMS file submit with online text

## Root cause (from Moodle 5.0 source, branch MOODLE_500_STABLE)
- `mod/assign/externallib.php` `save_submission()` passes `plugindata` to `assign::save_submission()` (`mod/assign/locallib.php`), which calls `save()` of **every** enabled and visible submission plugin.
- The online text plugin declares `onlinetext_editor` as `VALUE_OPTIONAL` (`get_external_parameters()`), so Moodle accepts a request without it.
- `assignsubmission_onlinetext::save()` (`mod/assign/submission/onlinetext/locallib.php`) then calls `file_postupdate_standard_editor()` (`lib/filelib.php`). With no editor array, `$editor['text']` and `$editor['format']` are null. `save()` inserts `onlineformat = null`, and `db/install.xml` declares `onlineformat` as `NOTNULL="true"`. The insert fails with a DB write exception, shown as "Error writing to database".
- `submission_is_empty()` returns true when `onlinetext_editor` is unset, but `new_submission_empty()` only needs one non-empty plugin (the file plugin), so the request reaches `save()` of the text plugin.
- `assignsubmission_file::save()` only needs `files_filemanager` (`VALUE_OPTIONAL`).

## Change
- `app/lms/submit.py` `perform_submit()`: for a file submission with `rules.text_enabled`, add `onlinetext_editor = {text, format, itemid}`.
  - `text`/`format`: the existing online text and format from `mod_assign_get_submission_status` (`lastattempt.submission.plugins[type=onlinetext].editorfields`), else `""` and 1 (FORMAT_HTML).
  - `itemid`: a fresh id from `core_files_get_unused_draft_itemid`. Already in `WRITE_FUNCTIONS` (used by the text submit), `lib/db/services.php` lists it for `MOODLE_OFFICIAL_MOBILE_SERVICE`, type write but it only allocates an id. It is never the `files_filemanager` id: `file_save_draft_area_files()` would sync the files area against that draft.
- Without `text_enabled` the payload is unchanged.
- `parse_state()` now also returns `text`, `text_format`, `text_embedded`.

## Existing text with embedded files (decision)
`mod_assign_get_submission_status` returns the text after `format_text` and `pluginfile.php` URL rewriting (externallib `get_plugins_data`), not the stored `@@PLUGINFILE@@` text. Sending it back would store rewritten URLs and a new empty draft would orphan or delete the embedded files. So when the text contains `@@PLUGINFILE@@` or `pluginfile.php`, the bot refuses: `lms_tugas_cek` lists it as a blocker and `perform_submit` refuses before uploading. Nothing is lost silently.
Known limit: for text without embedded files the returned text is the formatted HTML, saved with the returned format. Markdown or filter output may be stored as its rendered HTML.

## Step reporting
`perform_submit` tags a raised `LmsError` with `.step`, or returns `SubmitResult.step`. `lms_tugas_kumpul` returns `Belum berhasil (langkah=<step>). <text>`; the trace (`app/agent/trace.py`) reads `(langkah=...)` and marks any `lms_tugas_kumpul` result not starting with `Berhasil` as `gagal`. Moodle's `message` is shown after `safe_detail()` (no URLs, control characters, max 160 characters); `debuginfo` is never read.
Success additionally needs the kept text to still be present after the save.

## Sources used
- https://raw.githubusercontent.com/moodle/moodle/MOODLE_500_STABLE/mod/assign/externallib.php (`save_submission*`, plugin data structure with `editorfields`)
- .../mod/assign/locallib.php (`save_submission`, `new_submission_empty`)
- .../mod/assign/submission/onlinetext/locallib.php (`save`, `submission_is_empty`, `get_external_parameters`, `get_editor_text`)
- .../mod/assign/submission/onlinetext/db/install.xml (`onlineformat` NOT NULL)
- .../mod/assign/submission/file/locallib.php (`save`, `get_external_parameters`)
- .../lib/filelib.php (`file_postupdate_standard_editor`)
- .../lib/db/services.php (`core_files_get_unused_draft_itemid`)
Exa was not available; official source code was read directly.

## Unverified on the real Example University LMS
- Availability of `core_files_get_unused_draft_itemid` for the user's token (it is already used by the text submit).
- Whether the editor `itemid` is mandatory: the source shows an empty/zero itemid is accepted (text stored as is), so the allocator is conservative.
