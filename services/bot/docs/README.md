# Second Brain Bot documentation

Documents are grouped by purpose: setup, task guides, reference, explanation and operations.

## Overview

- [System overview](system-overview.md): how the three Second Brain services fit together.
- [Migration map](readme-migration-map.md): where each section of the previous README now lives.

## Getting started

- [Telegram setup](getting-started/telegram-setup.md): create the bot with BotFather and find your user ID.
- [Local development](getting-started/development.md): virtual environment, tests, running the bot locally.

## Guides

- [Host preparation](guides/host-preparation.md): folders, permissions, `bridge.db` and container names on the VPS.
- [Deploy to Coolify](guides/deploy-coolify.md): the full deployment procedure.

## Reference

- [Configuration](reference/configuration.md): every environment variable, grouped by feature.
- [Commands](reference/commands.md): every command and message type.
- [Features](reference/features.md): the feature list.

## Explanation

- [Message routing](explanation/message-routing.md): which route each message takes.
- [Note and upload names](explanation/note-and-upload-names.md): how notes and uploads are named and placed.
- [Media Perception Worker](explanation/media-perception-worker.md): photos, scanned PDFs and voice, fallback chains, privacy, quotas.
- [Upload to Drive](explanation/upload-to-drive.md): attachments list, `drive_upload` and folder routing.
- [Semester course folders](explanation/semester-course-folders.md): `courses/<tahun>-<ganjil|genap>/<matkul>/`.
- [Preview in Telegram](explanation/preview.md): the Web App "Buka" button.
- [Follow-up chat](explanation/follow-up-chat.md): conversations after `/ask`.
- [Course picker](explanation/course-picker.md): `/matkul`.
- [Daily capture](explanation/daily-capture.md): voice, link and photo.
- [Routines](explanation/routines.md): `/routine`.
- [LMS](explanation/lms.md): Moodle materials, schedule, assignments and sync docs.
- [Bankless /ask](explanation/bankless-ask.md): how `/ask` picks Hindsight banks.
- [Interactive menu](explanation/interactive-menu.md): home card, hubs and buttons.
- [Personal agent](explanation/personal-agent.md): providers, tools, routines, limits.
- [Security notes](explanation/security-notes.md): full security notes.

## Operations

- [Release checklists](operations/release-checklists.md): manual checks after each deploy.
- [Troubleshooting](operations/troubleshooting.md): symptoms, causes and fixes.
