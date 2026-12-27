# Troubleshooting

Start with `docker compose ps` and `docker compose logs <service>`. Services: `hindsight`, `gateway`, `drive`, `bot`.

## `docker compose up` stops with "Set ... in .env"

A required value is empty. The message names the variable. See [Configuration](configuration.md#required-values).

## `hindsight` stays "starting" or "unhealthy"

- The first start downloads or prepares models and can take minutes. The health check waits 180 seconds before it counts failures.
- Not enough memory. Hindsight needs about 4 GB. Raise `HINDSIGHT_MEM_LIMIT` or free memory (`docker stats`).
- Check `docker compose logs hindsight` for LLM errors. A wrong `HINDSIGHT_API_LLM_API_KEY` or provider shows up when the first memory is retained, not at start.
- The health check runs `python` inside the official image. If your image version has no `python` on the path, override the check in a compose override file. Unverified on a real host.

## `gateway` exits at start

The log names the variable (for example `OWNER_PASSWORD_HASH`). Common causes: `PUBLIC_BASE_URL` is `http://` on a non-local host (https is required), `SESSION_SECRET` shorter than 32 characters, a hash pasted with extra spaces or quotes.

## Login says the password is wrong

Generate the hash again with `python3 -m gateway.hashpw` and paste the whole `scrypt:...` line. After 5 failures an IP is locked out for a while.

## Client says "unauthorized" or cannot sign in

- `PUBLIC_BASE_URL` must equal the URL the client uses, including `https`.
- `ALLOWED_REDIRECT_PREFIXES` replaces the built-in ChatGPT prefixes. List all you need.
- Behind a proxy that buffers streams: disable buffering for `text/event-stream` and raise the idle timeout.

See also the [gateway troubleshooting](../services/gateway/docs/operations/troubleshooting.md).

## `drive`: LMS tools missing in the gateway, or HTTP 421

The drive service answers 421 for an unknown `Host` header. The default `MCP_ALLOWED_HOSTS` includes `drive`. If you set the variable yourself, keep `drive` in the list. Also set `DRIVE_UPSTREAM_ENABLED=true`, a matching `DRIVE_MCP_TOKEN`, `LMS_ENABLED=true` and the tool names in `LMS_TOOL_ALLOWLIST`.

## `drive`: "the drive is mounted read-only" or write errors

Writes need `DRIVE_WRITE_ENABLED=true`. The volume is writable by uid 1000. For a bind mount you added yourself, run `chown -R 1000:1000 <folder>`.

## `drive` exits: DRIVE_MCP_TOKEN is required

Set a token of at least 24 characters (`openssl rand -hex 32`). The same applies to the bot's `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_ID`: the service exits at start and the log names the variable.

## `bot`: 409 Conflict

Two processes poll the same token. Stop the other one (also a local run with the same token).

## Notes are not showing up in Hindsight

Start the drive profile. Check `docker compose logs drive` for ingest lines, that `INGEST_ENABLED` is not `false`, and that the folder name is `notes` (or your `GERBANG_BANK_NOTES`). Ingest waits `INGEST_DEBOUNCE_SECONDS` (30) after a change.

## Ports already in use

Change `GATEWAY_HOST_PORT`, `DRIVE_HOST_PORT` or `HINDSIGHT_UI_HOST_PORT` in `.env`.

## Permission denied on a volume

Named volumes take their owner from the image (uid 1000). A volume created by an older run as root keeps root. Fix: `docker run --rm -v gerbang_<volume>:/d alpine chown -R 1000:1000 /d`.

## Per-service pages

[Gateway](../services/gateway/docs/operations/troubleshooting.md), [drive](../services/drive/docs/operations/troubleshooting.md), [bot](../services/bot/docs/operations/troubleshooting.md).
