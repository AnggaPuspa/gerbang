# Tasks

## A. Cache-stable prefix and dynamic tail
- [x] Remove the time line from `_HEAD`; `chat_system_prompt()` and `routine_system_prompt()` take no time.
- [x] `app/agent/tail.py`: time with weekday and WITA, service status line.
- [x] Runner appends the tail once to the first user message (text part for vision), not per loop iteration, not persisted.
- [x] Move the service status line out of the primer; primer stays in the system message, stable until TTL refresh.
- [x] Sort tools by name in `ToolRegistry.openai_tools`.
- [x] Check `llm._clean_messages` and `shrink_request` keep order, tool-call pairs and image parts.
- [x] Tests in `tests/test_cache_stable_prefix.py`; adapt existing prompt, primer, runner and integration tests.
- [x] README section and this spec.
- [ ] Live check of cache hit rate on the real provider (cannot be done offline).

## B. Session summary compaction
- [x] `session_summary` table, `store_summary.py` DDL and the v4 to v5 migration (`bot_v2.db` fixture still migrates; version asserts updated).
- [x] `app/agent/session_summary.py`: deterministic extractor, dedupe, newest first, 1200 characters, idempotent merge.
- [x] `app/agent/compaction.py`: fold before the window, the idle limit, the 40-row cap and the purge, with a `folded_id` cursor.
- [x] Fenced `Ringkasan sesi` block at the start of the history; `/baru` and `ag:new` delete it.
- [x] `SESSION_SUMMARY_TTL_HOURS` in config (1-720, default 72), `.env.example` and README.

## C. Continuity evals
- [x] Two files saved then LMS submit next turn (`tests/test_memory_continuity.py`, eval `memori_dua_file_lalu_kumpul_lms`).
- [x] Confirmation, Batal, revision (`memori_batal_lalu_revisi`).
- [x] Failed turn after a successful write, then retry (`memori_gagal_setelah_tulis_coba_ulang`).
- [x] Attachment list after restart (`memori_daftar_lampiran_setelah_restart`, `tests/test_session_attachments.py`).
- [x] Prefix stability between turns: byte-exact test in `tests/test_cache_stable_prefix.py`, referenced from `scenarios_memory.py`.
- [x] Early path recalled after more than 8 turns; clean after `/baru` (`memori_ringkasan_sesi_setelah_8_giliran`, `test_f_*`).
- [x] Eval scenario count range raised to 55 (49 scenarios now). `baseline.json` is the stale legacy score (30 scenarios) and was left untouched on purpose.
