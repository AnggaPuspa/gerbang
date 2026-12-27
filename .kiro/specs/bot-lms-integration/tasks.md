# Tasks: LMS integration

- [x] 1. LMS core: config, Moodle REST client with allowlist, parsers, `lms.db`, schedule sources, sync, ledger notifications, `scripts/lms_probe.py`
- [x] 2. Commands `/jadwal`, `/tugas`, `/materi`, `/lms`; routine kind `lms`; `/ask` LMS context; material tracking and opt-in download
- [x] 3. Sync docs: `app/lms/docs.py` (`jadwal.md`, `matkul-aktif.md`, `tugas-status.md`, `snapshot.json`), listener wiring in `app/main.py`, `LMS_DOCS_DIR`
- [x] 4. Compose mount for `_lms` (`LMS_DOCS_HOST_PATH`), `_materi` mount kept consistent
- [x] 5. Exclude `_`-prefixed folders from `/matkul`, `/quiz`, `/refresher`, `list_course_folders` and Hindsight-derived course names
- [x] 6. README (features, commands, config table, host prep, checklist, security), `.env.example`, this spec
- [x] 7. Tests: `tests/test_lms_docs.py` plus the earlier LMS suites
- [ ] 8. Manual, on the VPS: run `scripts/lms_probe.py` against the real LMS, verify the schedule source, follow the README LMS checklist
- [ ] 9. gerbang-drive read-only tools over `snapshot.json` (separate repo, FEAT-005)
