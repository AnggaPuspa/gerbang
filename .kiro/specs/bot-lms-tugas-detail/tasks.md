# Tasks: lms_tugas_detail

- [x] 1. HTML to text (`app/lms/html_text.py`) and assignment detail model and fetch (`app/lms/assign_detail.py`), fixtures `assignments.json` and `submission_status.json`
- [x] 2. Attachment reader (`app/agent/lms_detail_read.py`): caps, PDF/DOCX/TXT, scan and image through the Media Perception Worker
- [x] 3. Tool `lms_tugas_detail` (`app/agent/tools_lms_detail.py`), Drive save (`app/agent/lms_detail_save.py`), registration in `setup.py` and the eval world
- [x] 4. Config `LMS_TUGAS_DETAIL_MAX_ATTACH`, `LMS_TUGAS_DETAIL_TEXT_MAX_CHARS`, `LMS_TUGAS_DETAIL_MAX_MB`
- [x] 5. Prompt rule, tool description, router words, guard category, per-call `ToolRecord.writes`
- [x] 6. Eval scenarios `buka_soal_tugas`, `soal_uas_entrepreneur`, `lms_tugas_detail_kosong`
- [x] 7. `scripts/lms_probe.py --assign <id>` (keys and types only)
- [x] 8. README, `.env.example`, this spec, tests (`tests/test_lms_detail_wiring.py` and the earlier suites)
- [ ] 9. Manual, on the VPS: run the probe with `--assign`, try the three cases in design.md
