# Documentation index

Documents are grouped by purpose: tutorials and setup, task guides, reference, explanation, and operations.

## Overview

- [System overview](system-overview.md): how the three Second Brain services fit together.
- [Migration map](readme-migration-map.md): where each section of the previous README now lives.

## Getting started

- [Development](getting-started/development.md): run locally, quick test, test suite.

## Guides

- [Deploy to Coolify](guides/deploy-coolify.md): DNS, compose resource, host folders and permissions, networks, Traefik, verification.
- [Enable write mode](guides/enable-write-mode.md): turn on the write tools and `/upload`, test them, turn them off.
- [Connect MCP clients](guides/connect-clients.md): Kiro example and `autoApprove` for the LMS tools.

## Reference

- [Configuration](reference/configuration.md): every environment variable, grouped by feature, plus compose pass-through.
- [Code structure](reference/structure.md): the `app/` layout.
- [MCP tools](reference/mcp-tools.md): Drive tools, snapshot LMS tools, live LMS tools, access rules.
- [Write tools](reference/write-tools.md): the five optional write tools and their safety rules.
- [Binary upload](reference/binary-upload.md): the `/upload` contract, limits, errors.
- [File preview](reference/file-preview.md): `create_preview_link` and the `/p/` routes.
- [Auto-ingest rules](reference/auto-ingest.md): folder to bank mapping, per-file flow, delete sync.

## Explanation and design records

- [Binary upload design](binary-upload-design.md): the design and the reasons for the decisions.
- [File preview design](file-preview-design.md): the design, threat model, and sources.
- [Live LMS tools](explanation/lms-live-tools.md): how the live Moodle tools stay read-only, keep the token safe, and treat LMS text as data.

## Operations

- [Troubleshooting](operations/troubleshooting.md): symptoms, causes, and fixes.
