# Kiro specs

Gerbang is built spec-driven with Kiro. Specs are copied from the three original private repositories, sanitized (domains, names, IDs, and personal data replaced with placeholders), and kept in full: requirements, design, tasks, and Kiro metadata.

## Mapping (old to new)

| Original repository | Original path | New path |
| --- | --- | --- |
| bot | `.kiro/specs/actionable-agent/` | `.kiro/specs/bot-actionable-agent/` |
| bot | `.kiro/specs/agent-harness/` | `.kiro/specs/bot-agent-harness/` |
| bot | `.kiro/specs/cache-stable-prefix-compaction/` | `.kiro/specs/bot-cache-stable-prefix-compaction/` |
| bot | `.kiro/specs/daily-capture-routines-natural-ask/` | `.kiro/specs/bot-daily-capture-routines-natural-ask/` |
| bot | `.kiro/specs/followup-chat-and-course-quiz/` | `.kiro/specs/bot-followup-chat-and-course-quiz/` |
| bot | `.kiro/specs/llm-resilience/` | `.kiro/specs/bot-llm-resilience/` |
| bot | `.kiro/specs/lms-integration/` | `.kiro/specs/bot-lms-integration/` |
| bot | `.kiro/specs/lms-submit-onlinetext/` | `.kiro/specs/bot-lms-submit-onlinetext/` |
| bot | `.kiro/specs/lms-tugas-detail/` | `.kiro/specs/bot-lms-tugas-detail/` |
| bot | `.kiro/specs/media-perception-worker/` | `.kiro/specs/bot-media-perception-worker/` |
| bot | `.kiro/specs/multi-attachment-routing/` | `.kiro/specs/bot-multi-attachment-routing/` |
| bot | `.kiro/specs/personal-agent/` | `.kiro/specs/bot-personal-agent/` |
| bot | `.kiro/specs/preview-webapp-button/` | `.kiro/specs/bot-preview-webapp-button/` |
| bot | `.kiro/specs/prompt-restructure-profile-primer/` | `.kiro/specs/bot-prompt-restructure-profile-primer/` |
| bot | `.kiro/specs/second-brain-bot/` | `.kiro/specs/bot-second-brain-bot/` |
| bot | `.kiro/specs/semester-course-folders/` | `.kiro/specs/bot-semester-course-folders/` |
| bot | `.kiro/specs/session-trace-memory/` | `.kiro/specs/bot-session-trace-memory/` |
| bot | `.kiro/specs/telegram-ui-overhaul/` | `.kiro/specs/bot-telegram-ui-overhaul/` |
| bot | `.kiro/specs/vision-upload-naming/` | `.kiro/specs/bot-vision-upload-naming/` |

Counts: bot 19 of 19 spec folders mapped, drive 0 (no `.kiro` in that repository), gateway 0 (no `.kiro` in that repository). Steering files: 0 found, hooks: 0 found, so `.kiro/steering/` and `.kiro/hooks/` start empty.

Specs written for this release: `.kiro/specs/gerbang-open-source-release/`.

Spec folders are prefixed with the service name (`bot-`, `drive-`, `gateway-`) so names cannot collide.
