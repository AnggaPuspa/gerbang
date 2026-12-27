# Troubleshooting

Each item lists the symptom, the cause, and the fix.

- **421 Misdirected Request.** The Host header is not in `MCP_ALLOWED_HOSTS`. Add the host to the list. Behind the gateway the Host is the internal service name (`drive:8000` with the compose file), so keep `drive` in the list (it is in the compose default).
- **401.** The header `Authorization: Bearer <token>` is missing or wrong. Send the value of `DRIVE_MCP_TOKEN`.
- **`watcher_running: false` in `ingest_status`.** The watchdog failed to start (for example the inotify limit). Ingest still runs through the scan every 60 seconds. The limit can be raised on the host with `sysctl fs.inotify.max_user_watches=524288`.
- **`the drive is mounted read-only` when writing.** The `/drive` mount is `ro`. The root compose file mounts it read-write, so this appears only if your override file uses `:ro`. Locally set `DRIVE_MOUNT_MODE=rw`.
- **`permission denied` when writing.** The Drive folder is not owned by uid 1000 or is not writable by its group.
- **LMS tool answers `missing`.** The bot has not written `courses/_lms/snapshot.json`. Check `LMS_WS_TOKEN` and the `_lms` mount in the bot, then run `/lms` in Telegram.
- **LMS tool answers `stale`.** The bot sync stopped for more than 3 hours (the LMS token was rejected, the network, or the `_lms` folder is not writable). Check `/lms`.
- **Live LMS tool says the token is invalid or expired.** The Moodle web service token in `LMS_WS_TOKEN` was rejected. Ask the owner for a new token and set it in `.env` (or the Coolify environment).
- **Live LMS tool says the LMS cannot be reached.** Network failure, timeout, or a Moodle error. Check `LMS_BASE_URL`, and that Moodle exposes the function to the token. Raise `LMS_LIVE_TIMEOUT_SECONDS` if the LMS is slow.
- **No live LMS tools in the tool list.** Both `LMS_ENABLED=true` and a non-empty `LMS_WS_TOKEN` are required. `lms_nilai` also needs `LMS_GRADES_ENABLED=true`.
- **A file stays in `error` after the problem is fixed.** Call `trigger_ingest` for that path, or change the file.
- **`permission denied` when reading a file.** The container runs as uid 1000 and can only read Drive files that uid 1000 (or "others") may read. Check with `ls -ln` in the FileBrowser data folder.
- **Log says `Cannot open the state database ...`.** The `./state` folder is not writable by uid 1000. Named volumes are created owned by uid 1000. For a bind mount you added, run `chown -R 1000:1000` on the folder. See [Deploy the drive service](../guides/deploy.md#volumes).

Back to the [documentation index](../README.md).
