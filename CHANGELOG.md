# Changelog

All notable changes to Gerbang are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-27

First public release. Gerbang was extracted from a private single-user deployment of three
services (bot, drive, gateway) and generalized for any deployment.

### Changed (deliberate differences from the original private deployment)

These defaults differ from the single-user deployment Gerbang was extracted from. Set the
variables named below to get the old behavior back.

- **Gateway is read-only by default.** `TOOL_ALLOWLIST` now defaults to
  `list_banks,recall,reflect`. `retain` (and `sync_retain`) are available only when you add
  them explicitly. Before, `retain` was in the default list.
- **Static API keys follow the allowlist.** `STATIC_KEY_TOOL_POLICY` now defaults to
  `allowlist`. Before it was `full`, which gave static keys every upstream tool and would have
  bypassed the read-only default. Set `full` only for a key you fully trust.
- **Token authentication stays mandatory** on the MCP endpoint: no OAuth token or static key,
  no access. The gateway still refuses to start without `OWNER_PASSWORD_HASH`,
  `SESSION_SECRET`, `UPSTREAM_API_KEY` and `PUBLIC_BASE_URL`.
- **LMS is off everywhere** (`LMS_ENABLED=false` by default) in the bot, the drive service and
  the gateway.
  - Bot: a token alone no longer enables LMS. `LMS_ENABLED=true` requires `LMS_BASE_URL`
    (https) and `LMS_WS_TOKEN`; otherwise the bot exits with a message naming the variable.
    No LMS sync, notices or agent tools exist while it is off. There is no default LMS URL.
  - Drive: `LMS_ENABLED` replaces `LMS_LIVE_ENABLED` (the old name still works when
    `LMS_ENABLED` is unset). With LMS off the snapshot tools (`lms_jadwal`, `lms_tugas`,
    `lms_cari_materi`, `lms_status`) are no longer registered either. They were always on before.
    `LMS_BASE_URL` is required when enabled.
  - Gateway: `LMS_TOOL_ALLOWLIST` is ignored unless `LMS_ENABLED=true`, which also needs
    `DRIVE_UPSTREAM_ENABLED=true`.
- **Sensitive LMS features are separate opt-ins**, default off: `LMS_GRADES_ENABLED` (the
  `lms_nilai` tool, in the bot, drive and gateway) and `LMS_SUBMIT_ENABLED` (assignment
  submission from Telegram, bot only).
- **Time zone is `UTC` by default** and set with `GERBANG_TIMEZONE` (`TIMEZONE` and `TZ` are
  fallbacks). The fixed `Asia/Makassar` zone and the `WITA` label are gone. Times shown to the
  user, stored capture timestamps, note folders, quiet hours, schedules and cron use the
  configured zone. Existing captured timestamps keep their old `+08:00` offset. Set
  `GERBANG_TIMEZONE=Asia/Makassar` to keep the previous behavior. An invalid value stops the
  service at start.
- **Bank and folder names are configurable with generic defaults**: `GERBANG_BANK_PROFILE`
  (`profile`, was `personal`), `GERBANG_BANK_NOTES` (`notes`) and `GERBANG_BANK_COURSES`
  (`courses`). Use the same values in the bot, drive and gateway. The profile bank is never
  ingested by the drive service. Set `GERBANG_BANK_PROFILE=personal` to keep an existing
  bank.
- **`INGEST_PROJECT_BANKS` has no default** (it was a list of four private project banks).
- **No vendor default model.** `NVIDIA_MODEL` has no default; a provider needs a key and a
  model. The bot has a generic OpenAI-compatible provider (`LLM_BASE_URL`, `LLM_API_KEY`,
  `LLM_MODEL`, `LLM_VISION`, preset `llm`), listed first in `AGENT_PROVIDER_ORDER`.
- **The bot runs without AI.** With no provider it starts in capture-only mode.
  `AI_ENABLED=true` turns a missing provider into a startup error naming the variables to set;
  `AI_ENABLED=false` switches the agent off even when keys are set.
- **The bot runs without Drive.** `BRIDGE_DB_PATH` and `DRIVE_MCP_HEALTH_URL` now default to
  empty, which skips the Drive health and ingest checks, shows "Drive: not used (optional)" in
  `/status` (`GERBANG_LANG=id`: "Drive: tidak dipakai"), and omits the Drive tools. Set them to use gerbang-drive. The preview tool is only
  registered when a Drive mount or the Drive MCP is configured.
- **Course label cleanup is generic by default.** Indonesian campus labels (`Kelas A`, `PAGI`,
  `SORE`, `reguler`, ...) are stripped only with `GERBANG_COURSE_LABEL_PRESET=id`. Semester
  detection accepts Fall, Spring, Autumn, Odd and Even next to Ganjil, Genap and Gasal.
- Compose files: the gateway defaults follow the code (`STATIC_KEY_TOOL_POLICY=allowlist`,
  read-only `TOOL_ALLOWLIST`), the drive service gets `LMS_ENABLED`, and the bot, drive and
  gateway pass `GERBANG_TIMEZONE` and `GERBANG_BANK_*`.

### Added

- Monorepo with `services/bot`, `services/gateway` and `services/drive`, one root
  `docker-compose.yml` (profiles `drive` and `bot`), one root `.env.example`, deployment guides
  for Coolify and Traefik, and user documentation in `docs/`.
- Community files: `README.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, issue
  forms and a pull request template.
- Release tooling: `scripts/scan.sh` (gitleaks, denylist, email, IP and entropy checks), ruff
  and mypy baselines, and GitHub Actions workflows for CI and for publishing images to GHCR.
- Spec-driven development history in `.kiro/specs/` (19 bot specs and the release spec).
- **English by default, Indonesian on request: `GERBANG_LANG=en|id`** in the bot, gateway and
  drive service. Before, every user-facing string was Indonesian. Covered: Telegram replies,
  buttons, menus and help, LMS notices and views, Drive action results, upload errors, LLM
  system prompts (they tell the model which language to answer in), the gateway login,
  consent and error pages, and drive LMS and preview messages. Each service has `t(key, **kw)`
  with an `en` and an `id` catalog; tests check that both have the same keys and placeholders.
  Unknown values fall back to `en` with a warning. Set `GERBANG_LANG=id` to keep the old
  language. `/jadwal` and the drive `lms_jadwal` tool also accept English day names.
- `scripts/i18n_coverage.py` and [docs/i18n.md](docs/i18n.md): per-module i18n coverage.

### Known gaps

- i18n is partial. About 59% of the bot's user-facing string constants, 100% of the gateway's
  and 81% of the drive service's are in the catalogs (measured by `scripts/i18n_coverage.py`,
  an upper bound). Still Indonesian: output of the bot's agent tools, the LMS submission flow,
  generated LMS documents, and the drive LMS tool descriptions. Command names such as `/catat`
  and `/jadwal` and the JSON field names of the drive LMS tools stay Indonesian. See
  [docs/i18n.md](docs/i18n.md) and [docs/ROADMAP.md](docs/ROADMAP.md).

### Removed

- The `WITA` constants, `Asia/Makassar` defaults and the "campus" wording in user-facing
  strings; unused imports in the bot.

### Kept on purpose

- The routine parser still understands the Indonesian zone words `WIB`, `WITA` and `WIT` typed
  after a time ("jam 8 WITA"), and shows those labels for those three zones.

[0.1.0]: https://github.com/AnggaPuspa/gerbang/releases/tag/v0.1.0
