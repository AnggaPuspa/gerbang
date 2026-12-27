# Requirements: Gerbang open source release

## Introduction

Gerbang is a self-hosted MCP gateway that connects AI clients to a person's memory (Hindsight),
files, and LMS. Three private repositories (Telegram bot, MCP gateway, Drive MCP server) become one
public monorepo with a clean history and no personal data.

## Glossary

- **Gerbang**: the project and the public repository `gerbang`.
- **Service**: one of `bot`, `gateway`, `drive`, each under `services/`.
- **Denylist**: a private file of patterns for personal identifiers, kept outside the repository.
- **Sanitize**: replace personal data with generic placeholders without changing structure or decisions.

## Requirements

### 1. Clean of personal data
1. THE repository SHALL contain no secrets, tokens, passwords, API keys, server IPs, personal domains, emails, student IDs, campus names, course IDs, or note contents.
2. WHEN `scripts/scan.sh` runs, THE scan SHALL report zero findings from gitleaks (tree and history) and from the denylist, email, IP, and metadata checks.
3. THE git history SHALL start at a single clean root and use only the neutral identity "Gerbang Maintainers".
4. THE repository SHALL NOT include `.env` files, state databases, or runtime data.

### 2. Generic, not one campus
1. THE LMS integration SHALL be a generic, optional Moodle adapter that can be disabled completely.
2. Drive access SHALL be a plain mounted folder and SHALL be optional.
3. THE AI provider SHALL be any OpenAI-compatible endpoint chosen by configuration.
4. Features that touch sensitive data (for example grades) SHALL default to off.
5. THE default language of docs and bot messages SHALL be English, with Indonesian supported.

### 3. Easy to self-host
1. ONE `docker compose up` SHALL start the required services, with the official Hindsight image.
2. Deploy guides SHALL cover plain Docker Compose and Coolify.
3. EVERY service SHALL expose a health check.
4. THE Compose files SHALL contain no hard-coded domains or Traefik labels.

### 4. Security
1. THE gateway SHALL default to a read-only tool allowlist, and write tools SHALL need an explicit allowlist entry.
2. Token authentication SHALL be required on public MCP endpoints.
3. `SECURITY.md` SHALL explain how to report a vulnerability.

### 5. Open source completeness
1. THE repository SHALL include README, LICENSE (MIT), CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, CHANGELOG, issue and pull request templates.
2. CI SHALL run lint, typecheck, tests, image builds, and a secret scan on every pull request.
3. Release `v0.1.0` SHALL publish images to GitHub Container Registry.

### 6. Kiro specs travel with the code
1. EVERY spec folder from the old repositories SHALL be copied to `.kiro/specs/<service>-<name>/`, sanitized, with no spec dropped.
2. Identical steering files SHALL be merged by content hash, different ones kept separate.
3. `.kiro/README.md` SHALL map old paths to new paths with counts.
4. Specs SHALL be scanned like any other file.

### 7. Code quality
1. CODE SHALL follow feature-first layout, clean code, bounded file and function size, explicit error handling, and tests for core logic.
2. Dead code, experiments, and personal TODOs SHALL be removed.

## Out of scope

Hosting or managed cloud, and changes to the private production deployment.
