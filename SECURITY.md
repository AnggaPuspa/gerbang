# Security policy

## Reporting a vulnerability

Report vulnerabilities privately with GitHub private vulnerability reporting:

1. Open the [Security tab](https://github.com/AnggaPuspa/gerbang/security) of this repository.
2. Choose **Report a vulnerability** and describe the problem, the affected service and version, and steps to reproduce.

Do not open a public issue or pull request for a vulnerability, and do not post secrets, tokens or
personal data anywhere in the repository. If you accidentally exposed a secret, rotate it first, then tell us.

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x (latest release) | Yes |
| Older or unreleased commits | No |

While the project is pre-1.0, fixes go into the latest 0.1.x release.

## Scope

In scope: the three services (`services/gateway`, `services/drive`, `services/bot`), the root
`docker-compose.yml`, the Dockerfiles, and the release workflow. Examples: authentication or
authorization bypass on `/mcp`, OAuth flow flaws, tool policy bypass (for example reaching `retain`
when it is not allowed), path traversal in the drive service, secrets in logs or images, and SSRF.

Out of scope: vulnerabilities in Hindsight, Docker, your reverse proxy or your LLM provider (report
those upstream), deployments that ignore [docs/security.md](docs/security.md) (for example
publishing the Hindsight UI), and denial of service by an authenticated owner.

## What to expect

This is a volunteer project. We aim to acknowledge a report within 7 days, share an assessment
within 14 days, and fix confirmed issues in the next patch release. We credit reporters in the
changelog unless you ask us not to. Please give us a reasonable time to fix before you disclose.

The security model and its known limits are in [docs/security.md](docs/security.md).
