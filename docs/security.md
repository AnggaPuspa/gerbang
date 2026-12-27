# Security model

Gerbang is built for one owner who runs it on their own server. This page lists what the default deployment protects and what it does not.

## Defaults

- **No default secrets.** Compose stops when the Hindsight key, the tenant key, the session secret, the owner password hash or the public URL is missing.
- **Authentication is always required** on `/mcp`. There is no anonymous mode.
- **Read-only tools.** OAuth clients and static keys see `list_banks`, `recall` and `reflect` only. Names containing `delete`, `clear`, `drop`, `remove`, `purge`, `reset` or `wipe` are always refused.
- **Optional features are off:** drive writes, Moodle access, grades, assignment submission.
- **Local only ports.** Published ports bind to `127.0.0.1`. Put a TLS reverse proxy in front.
- **Hardened containers.** User 1000, `cap_drop: ALL`, `no-new-privileges`, memory limits, read-only root filesystem with a small tmpfs (all services except Hindsight, whose image writes to its home directory).
- **Tenant key stays server side.** Hindsight accepts only requests with the tenant key. Clients never see it.

## How access works

1. The client starts OAuth 2.1 with PKCE (S256). The gateway shows a login page. The owner enters the password (stored as a scrypt hash). Brute force is rate limited per IP.
2. The gateway issues short lived access tokens (1 hour) and rotating refresh tokens (30 days). Reuse of an old refresh token revokes the token family.
3. Tokens are bound to the gateway URL. A token for another audience is rejected.
4. Each call is checked against the tool policy, the bank rules (`WRITE_BANK_*`) and rate limits. One audit line is logged per call, without arguments or results.

More detail: [gateway security model](../services/gateway/docs/explanation/security-model.md), [residual risks](../services/gateway/docs/explanation/residual-risks.md), [threat model](../services/gateway/docs/threat-model.md) (Indonesian), [bot security notes](../services/bot/docs/explanation/security-notes.md).

## What you must do

- Serve the gateway over https. Set `PUBLIC_BASE_URL` to that exact URL.
- Choose an owner password of 12 or more characters and keep `.env` out of git and backups you share.
- Set `TRUST_PROXY=true` only when a proxy sets `X-Forwarded-For` and the gateway port is not reachable around it.
- Do not publish the Hindsight UI (port 9999). It has no login of its own.
- Add `retain` to `TOOL_ALLOWLIST` only if you want AI clients to write memory, and limit it with `WRITE_BANK_ALLOWLIST`.
- Treat `STATIC_API_KEYS` like passwords. `STATIC_KEY_TOOL_POLICY=full` gives a key every upstream tool.
- The bot mounts the drive volume read-write, because it writes notes and LMS documents into it. Run the bot only for a person you trust: the Telegram user ID in `TELEGRAM_ALLOWED_USER_ID` is the only gate.

## Data you send to third parties

- **LLM provider:** Hindsight sends note text to the provider you configure to extract memories. The bot sends chat text, voice and photos to its AI providers when AI is enabled.
- **Moodle:** with `LMS_ENABLED=true` the bot and drive call your Moodle site with your web-service token.
- **Telegram:** messages pass through Telegram servers.

Choose a local model (`HINDSIGHT_API_LLM_PROVIDER=ollama` and a base URL) if note text must not leave your machine.

## Unverified

The Compose file and the images were not run on a real Docker host during development (no Docker daemon was available). Tested offline: the service test suites and the compose structure checks. See [Unverified items](../services/gateway/docs/explanation/unverified.md).

## Report a vulnerability

Follow `SECURITY.md` in the repository root once it is published.
