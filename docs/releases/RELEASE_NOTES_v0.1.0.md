# Gerbang v0.1.0

First public release. Gerbang is one MCP gateway between your AI clients and your memory ([Hindsight](https://github.com/vectorize-io/hindsight)), your files and, optionally, your Moodle LMS. It is self-hosted and read-only by default.

## Highlights

- **Gateway** with OAuth 2.1 (PKCE, rotating refresh tokens), static keys, a tool allowlist, rate limits and an audit log. Clients can call `list_banks`, `recall` and `reflect` only, until you allow more.
- **Drive service** that exposes any mounted folder as MCP tools, with signed preview links, optional writes and uploads, and auto-ingest into Hindsight. It is optional.
- **Telegram bot** for capture and questions. It is optional, runs without an AI provider (capture only) and without the Drive service.
- **One `docker compose up`** for Hindsight and the gateway. The profiles `drive` and `bot` add the other services. Required secrets fail fast and containers are hardened.
- **English by default, Indonesian on request** with `GERBANG_LANG`.
- **Spec-driven history** in `.kiro/specs/`.

## Images

```
ghcr.io/anggapuspa/gerbang-gateway:0.1.0
ghcr.io/anggapuspa/gerbang-drive:0.1.0
ghcr.io/anggapuspa/gerbang-bot:0.1.0
```

Each image is also tagged `0.1` and `latest`. Linux amd64 only.

## Upgrade notes

There is no earlier public release. If you ran the private predecessors, read the "Changed" list in the [changelog](../../CHANGELOG.md): the defaults are safer (read-only gateway, UTC, LMS off, English) and each old behavior has a variable that brings it back.

## Known limits

- The Compose file and the images were validated with offline tests and structure checks. They were not run on a real Docker host before this release. Please report deployment problems.
- Translations are partial: about 59% of the bot's user-facing strings, 100% of the gateway's and 81% of the drive service's. See [docs/i18n.md](../i18n.md).
- The Hindsight health check, the Coolify profile steps and the Gemini CLI guide are unverified.
- The Moodle integration was built against one site's responses.
- Type checking is a lenient baseline. See [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Get started

[Getting started](../getting-started.md) takes about five minutes. Report problems through [issues](https://github.com/AnggaPuspa/gerbang/issues) and vulnerabilities as described in [SECURITY.md](../../SECURITY.md).

Full changelog: [CHANGELOG.md](../../CHANGELOG.md).
