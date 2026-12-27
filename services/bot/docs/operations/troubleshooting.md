# Troubleshooting

Each item lists the symptom, the cause and the fix.

## Telegram replies with 409 Conflict, or the bot stops receiving updates

- **Cause:** two processes poll the same bot token (a second container, or a local run with the production token).
- **Fix:** run exactly one instance. Use a separate test bot token for local development. The compose file sets `deploy.replicas: 1`.

## Captures fail with `⚠️ Gagal menyimpan catatan`

- **Cause:** the container runs as uid/gid 1000 and cannot write `notes/` in the drive volume. This happens when you replaced the `drive-data` volume with a host folder that uid 1000 does not own.
- **Fix:** run `chown -R 1000:1000` on that folder. See [Deploy the bot](../guides/deploy.md#volumes).

## The bot cannot write its database

- **Cause:** `/state` (the `bot-state` volume) was created by an older run as root.
- **Fix:** `docker run --rm -v gerbang_bot-state:/d alpine chown -R 1000:1000 /d`, then restart the bot.

## The monitor reports `bridge.db` as unreadable

- **Cause:** `BRIDGE_DB_PATH` is empty or wrong, or the drive service never started so the file does not exist yet.
- **Fix:** start the drive profile and set `BRIDGE_DB_PATH=/data/drive-state/bridge.db`. Compose mounts the `drive-state` volume read-only at `/data/drive-state`.

## The health check of gerbang-drive fails

- **Cause:** `DRIVE_MCP_HEALTH_URL` points at the wrong host, or the drive profile is not running.
- **Fix:** set `DRIVE_MCP_HEALTH_URL=http://drive:8000/health` (the compose service name is `drive`) and run `docker compose --profile drive up -d`.

## The bot exits at startup with a log line naming a variable

- **Cause:** a required variable is missing or a value is invalid (`TELEGRAM_*`, `FOLLOWUP_*`, `CAPTURE_*`, `AGENT_*`, `MCP_*`, `GROQ_VISION`, `MEDIA_*`). The value is never printed.
- **Fix:** correct the variable named in the log. See the [configuration reference](../reference/configuration.md).

## AI commands reply `AI belum dikonfigurasi.`

- **Cause:** `OPENROUTER_API_KEYS` or `OPENROUTER_MODELS` is empty. Text capture, `/status`, `/last`, `/undo` and the monitor still work.
- **Fix:** set both in the environment. Voice and photo capture are disabled on their own when `CAPTURE_AUDIO_MODELS` or `CAPTURE_VISION_MODELS` is empty.

## LMS folders are root-owned or not writable

- **Cause:** Docker creates a missing mount source as root, which the bot (uid 1000) cannot write.
- **Fix:** create the `_lms` (and `_materi`) folders first and `chown 1000:1000` them. With the root compose file the folders live in the `drive-data` volume, which is owned by uid 1000. See [Deploy the bot](../guides/deploy.md#volumes).

## `/ask` does not use the `personal` bank

- **Cause:** `HINDSIGHT_READ_BANKS` is an allowlist without `personal`. The old value `notes,courses` still works, but `/ask siapa saya` needs `personal` to be readable.
- **Fix:** set `HINDSIGHT_READ_BANKS=auto` or leave it unset.

## The "Buka" preview button does not appear

- **Cause:** `PREVIEW_BUTTON_ENABLED=false`, or gerbang-drive has no `create_preview_link` tool or is down, or the file type is not previewable.
- **Fix:** deploy gerbang-drive with `PUBLIC_BASE_URL` and `PREVIEW_SIGNING_KEY` set. Until then the bot offers `drive_send`. See [Preview](../explanation/preview.md).
