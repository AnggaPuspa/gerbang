# Tasks

## A. Prompt restructure
- [x] Measure prompt words and total instruction chars (before: 1074 words, 27179 chars).
- [x] Rewrite `app/agent/prompts.py` to principles (673 words).
- [x] Move tool micro rules into tool descriptions.
- [x] Remove duplicated bank rules from the five memory tool descriptions.
- [x] Fix stale `drive_*` references; test that referenced tool names exist.
- [x] Consolidate behavior rules in `app/agent/behavior_rules.py`; remove `AFTER_SAVE` from tool output.
- [x] Replace the personal name in the identity line with a neutral phrase.
- [x] `tests/test_instruction_budget.py`: word caps and total budget with headroom.
- [x] Update relocated assertions in existing tests.
- [x] Run full tests and offline evals.

## B. Profile primer
- [x] `<profil-pengguna>` block from the personal bank (read only, capped, fenced).
- [x] `PRIMER_TTL_SECONDS` (default 900, 30..86400), stale-while-refresh with timeout.
- [x] Config and `.env.example`.
- [x] Tests: fake reader, cap, TTL with fake clock, failure, stale refresh (`tests/test_primer_cache.py`).
- [ ] Live check of profile quality against the real personal bank (cannot be done offline).

## C. Persistent attachments
- [x] `session_attachment` table, migration to v4, fixture still passes.
- [x] Write-through cache in `RecentAttachments`, wall-clock TTL, cap, `/baru` clears, purge.
- [x] Attachment list on text, document-with-caption, photo and voice turns.
- [x] Tests: restart, TTL, `/baru`, dedupe, migration, visibility (`tests/test_session_attachments.py`).
- [x] README and `.env.example`.
- [x] Eval scenario `profil_dasar_dari_primer`; scenario `kumpul_tugas_berhenti_di_kartu` no longer
      expects the attachment line in the system prompt.
