# Roadmap

Planned work after the first release. Items are not promises and have no dates.

## i18n

Gaps left by the en/id release (details and per-module numbers in [i18n.md](i18n.md)):

- Translate the output strings of the bot's agent tools (`app/agent/tools_*.py`,
  `lms_detail_*.py`, `guards.py`, `guard_retry.py`, `preview.py`). They are about 250 strings
  and many tests assert them.
- Translate the LMS submission flow (`app/lms/submit.py`) and generated LMS documents
  (`app/lms/docs.py`).
- Localize the drive MCP tool descriptions (`lms_jadwal`, `lms_tugas`, `lms_cari_materi`,
  `lms_status`, live LMS tools). The descriptions are Python docstrings today.
- Offer English aliases for the Indonesian command names, or make them configurable.
- Run `scripts/i18n_coverage.py` in CI and fail when a module's remaining count grows.
