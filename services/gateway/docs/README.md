# Documentation index

Documents are grouped by purpose: tutorials and setup, task guides, reference, explanation, and operations.

## Overview

- [System overview](system-overview.md): how the three Second Brain services fit together.
- [Migration map](readme-migration-map.md): where each section of the previous README now lives.

## Getting started

- [Development](getting-started/development.md): local setup, tests, code layout.

## Guides

- [Deploy to Coolify](guides/deploy-coolify.md): DNS, compose resource, state folder, password hash, environment, Traefik, smoke test, and the optional drive upstream for LMS tools.
- [Connect clients](guides/connect-clients.md): ChatGPT, Claude, Claude Code, Gemini CLI, static keys, and the optional LMS tools with a manual end-to-end check.
- [Revoke access](guides/revoke-access.md): revoke tokens, clients, static keys, and recover from a leaked password.
- [Customize the OAuth pages](guides/customize-oauth-pages.md): change fonts or the logo and run the visual check.

## Reference

- [Configuration](reference/configuration.md): every environment variable, grouped by feature.
- [Endpoints](reference/endpoints.md): every HTTP path the gateway serves.

## Explanation

- [Security model](explanation/security-model.md): how authentication, tool policy, and the proxy are hardened.
- [Residual risks](explanation/residual-risks.md): what the design does not protect against.
- [Unverified items](explanation/unverified.md): what has not been tested against real systems.
- [OAuth pages](explanation/oauth-pages.md): the visual design, assets, CSP, and CIMD logo proxy.

## Operations

- [Troubleshooting](operations/troubleshooting.md): symptoms, causes, and fixes.

## Design records (mostly in Indonesian)

- [Design](design.md): sources, verified facts, assumptions, and decisions. The section "Multi-upstream and LMS tools" is in English.
- [Threat model](threat-model.md): threats and mitigations.
