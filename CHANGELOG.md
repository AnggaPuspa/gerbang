# Changelog

All notable changes to Gerbang are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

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
  empty, which skips the Drive health and ingest checks, shows "Drive: tidak dipakai" in
  `/status`, and omits the Drive tools. Set them to use gerbang-drive. The preview tool is only
  registered when a Drive mount or the Drive MCP is configured.
- **Course label cleanup is generic by default.** Indonesian campus labels (`Kelas A`, `PAGI`,
  `SORE`, `reguler`, ...) are stripped only with `GERBANG_COURSE_LABEL_PRESET=id`. Semester
  detection accepts Fall, Spring, Autumn, Odd and Even next to Ganjil, Genap and Gasal.
- Compose files: the gateway defaults follow the code (`STATIC_KEY_TOOL_POLICY=allowlist`,
  read-only `TOOL_ALLOWLIST`), the drive service gets `LMS_ENABLED`, and the bot, drive and
  gateway pass `GERBANG_TIMEZONE` and `GERBANG_BANK_*`.

### Removed

- The `WITA` constants, `Asia/Makassar` defaults and the "campus" wording in user-facing
  strings; unused imports in the bot.

### Kept on purpose

- The routine parser still understands the Indonesian zone words `WIB`, `WITA` and `WIT` typed
  after a time ("jam 8 WITA"), and shows those labels for those three zones.
