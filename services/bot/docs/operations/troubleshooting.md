# Troubleshooting

Each item lists the symptom, the cause and the fix. Paths with `<service-uuid>` use the Coolify service folder name.

## Telegram replies with 409 Conflict, or the bot stops receiving updates

- **Cause:** two processes poll the same bot token (a second container, or a local run with the production token).
- **Fix:** run exactly one instance. Use a separate test bot token for local development. The compose file sets `deploy.replicas: 1`.

## Captures fail with `⚠️ Gagal menyimpan catatan`

- **Cause:** the container runs as uid/gid 1000 and cannot write `notes/`.
- **Fix:** check ownership and permissions of the folder, for example `chown -R 1000:1000` on `notes`. See [Host preparation](../guides/host-preparation.md#1-make-sure-notes-exists).

## The bot cannot write its database

- **Cause:** `./state` (mounted at `/state`) is not owned by uid/gid 1000.
- **Fix:** `mkdir -p ./state && chown -R 1000:1000 ./state`. See [Host preparation](../guides/host-preparation.md#2-create-the-state-folder).

## The monitor reports `bridge.db` as unreadable

- **Cause:** `DRIVE_MCP_STATE_HOST_PATH` does not point to the directory that holds gerbang-drive's `bridge.db`. Compose appends `/bridge.db` to the value.
- **Fix:** set it to the **directory**, for example `/srv/drive-mcp/state`. Note that `.env.example` shows a value ending in `/bridge.db`, which is wrong for compose. See [Host preparation](../guides/host-preparation.md#3-locate-drive-mcp-servers-bridgedb).

## The health check of gerbang-drive fails

- **Cause:** `DRIVE_MCP_HEALTH_URL` uses a container name that differs from the real one (Coolify often adds a random suffix).
- **Fix:** list names with `docker ps --format '{{.Names}}'` and set `DRIVE_MCP_HEALTH_URL=http://<drive-mcp-container-name>:8000/health`. Do the same for `HINDSIGHT_API_BASE_URL` if the Hindsight container name differs.

## The bot exits at startup with a log line naming a variable

- **Cause:** a required variable is missing or a value is invalid (`TELEGRAM_*`, `FOLLOWUP_*`, `CAPTURE_*`, `AGENT_*`, `MCP_*`, `GROQ_VISION`, `MEDIA_*`). The value is never printed.
- **Fix:** correct the variable named in the log. See the [configuration reference](../reference/configuration.md).

## AI commands reply `AI belum dikonfigurasi.`

- **Cause:** `OPENROUTER_API_KEYS` or `OPENROUTER_MODELS` is empty. Text capture, `/status`, `/last`, `/undo` and the monitor still work.
- **Fix:** set both in the environment. Voice and photo capture are disabled on their own when `CAPTURE_AUDIO_MODELS` or `CAPTURE_VISION_MODELS` is empty.

## LMS folders are root-owned or not writable

- **Cause:** Docker creates a missing mount source as root, which the bot (uid 1000) cannot write.
- **Fix:** create the `_lms` (and `_materi`) folders first and `chown 1000:1000` them. See [Host preparation](../guides/host-preparation.md#5-prepare-the-lms-folders-only-when-lms-is-enabled).

## `/ask` does not use the `personal` bank

- **Cause:** `HINDSIGHT_READ_BANKS` is an allowlist without `personal`. The old value `notes,courses` still works, but `/ask siapa saya` needs `personal` to be readable.
- **Fix:** set `HINDSIGHT_READ_BANKS=auto` or leave it unset.

## The "Buka" preview button does not appear

- **Cause:** `PREVIEW_BUTTON_ENABLED=false`, or gerbang-drive has no `create_preview_link` tool or is down, or the file type is not previewable.
- **Fix:** deploy gerbang-drive with `PUBLIC_BASE_URL` and `PREVIEW_SIGNING_KEY` set. Until then the bot offers `drive_send`. See [Preview](../explanation/preview.md).
