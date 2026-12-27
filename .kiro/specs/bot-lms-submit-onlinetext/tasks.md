# Tasks

- [x] Prove the root cause from the Moodle 5.0 source.
- [x] `parse_state` reads the existing online text, format and embedded-file flag.
- [x] `perform_submit` sends `onlinetext_editor` for file submissions when online text is enabled.
- [x] Block (cek) and refuse (kumpul) when the existing text embeds files.
- [x] Step markers `unggah_draft`, `simpan_pengumpulan`, `kirim_final`, `verifikasi_status` in tool results and the trace.
- [x] Tests: `tests/test_lms_submit_onlinetext.py` (fake Moodle that reproduces the DB error).
- [x] README note.
