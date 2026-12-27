# Gerbang

One MCP gateway that connects any AI client to your memory (Hindsight), your files, and your LMS.
Self-hosted, read-only by default.

> Status: pre-release (v0.1.0 in preparation). Full documentation, Docker Compose quick start, and
> screenshots are added in later steps of the release plan.

## Repository layout

| Path | Service |
| --- | --- |
| `services/gateway` | `gerbang-gateway`: OAuth 2.1 and token protected MCP gateway in front of Hindsight |
| `services/drive` | `gerbang-drive`: MCP server for a mounted folder, file preview, optional live LMS tools |
| `services/bot` | `gerbang-bot`: Telegram capture and assistant bot (optional) |
| `.kiro/` | Spec-driven development history (specs, steering, hooks) |

## Built with Kiro

This project is built spec-driven with [Kiro](https://kiro.dev). The requirements, designs, and task
lists live in `.kiro/specs/`, one folder per feature, prefixed with the service name.
See [.kiro/README.md](.kiro/README.md).

## Pre-release scan

`GERBANG_DENYLIST=/path/outside/repo/denylist.txt scripts/scan.sh` runs gitleaks and the repository checks.

## License

[MIT](LICENSE).
