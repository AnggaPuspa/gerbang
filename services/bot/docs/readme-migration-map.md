# README migration map

Where each heading of the previous README went. The README is now short and task oriented. Reference and explanation content moved to `docs/`.

| Old heading | New location |
|---|---|
| `` # gerbang-bot `` | [README](../README.md) |
| `` ## Features `` | [Features](reference/features.md), summary in [README: Features](../README.md#features) |
| `` ## Commands `` | [Commands](reference/commands.md), summary in [README: Usage](../README.md#usage) |
| `` ### Message routing `` | [Message routing](explanation/message-routing.md) |
| `` ### Note and upload names `` | [Note and upload names](explanation/note-and-upload-names.md) |
| `` ### Reading photos and documents `` | [Media Perception Worker](explanation/media-perception-worker.md#reading-photos-and-documents) |
| `` ### Media Perception Worker `` | [Media Perception Worker](explanation/media-perception-worker.md#media-perception-worker) |
| `` #### Fallback chains `` | [Media Perception Worker](explanation/media-perception-worker.md#fallback-chains) |
| `` #### Media worker variables `` | [Media Perception Worker](explanation/media-perception-worker.md#media-worker-variables), also [Configuration](reference/configuration.md#media-perception-worker) |
| `` #### Privacy `` | [Media Perception Worker](explanation/media-perception-worker.md#privacy) |
| `` #### Quotas `` | [Media Perception Worker](explanation/media-perception-worker.md#quotas) |
| `` #### Deploy checklist (Coolify) `` | [Media Perception Worker](explanation/media-perception-worker.md#deploy-checklist-coolify) |
| `` ### Upload to Drive `` | [Upload to Drive](explanation/upload-to-drive.md) |
| `` ### Semester course folders (`courses/<tahun>-<ganjil\|genap>/<matkul>/`) `` | [Semester course folders](explanation/semester-course-folders.md) |
| `` ### Preview in Telegram (Web App button "Buka") `` | [Preview](explanation/preview.md) |
| `` ### Follow-up chat `` | [Follow-up chat](explanation/follow-up-chat.md) |
| `` ### Course picker (`/matkul`) `` | [Course picker](explanation/course-picker.md) |
| `` ### Daily capture (voice, link, photo) `` | [Daily capture](explanation/daily-capture.md) |
| `` ### Routines (`/routine`) `` | [Routines](explanation/routines.md) |
| `` ### LMS course materials (`/materi`) `` | [LMS](explanation/lms.md) |
| `` ### LMS integration (Moodle, read-only) `` | [LMS](explanation/lms.md) |
| `` #### Hindsight sync docs (`courses/_lms/`) `` | [LMS](explanation/lms.md) |
| `` ### Bankless `/ask` `` | [Bankless /ask](explanation/bankless-ask.md) |
| `` ### Interactive menu `` | [Interactive menu](explanation/interactive-menu.md) |
| `` ## Personal agent `` | [Personal agent](explanation/personal-agent.md) |
| `` ### Providers and fallback `` | [Personal agent](explanation/personal-agent.md#providers-and-fallback) |
| `` ### How messages reach the agent `` | [Personal agent](explanation/personal-agent.md#how-messages-reach-the-agent) |
| `` ### Tools `` | [Personal agent](explanation/personal-agent.md#tools) |
| `` ### Agent routines `` | [Personal agent](explanation/personal-agent.md#agent-routines) |
| `` ### Chat context `` | [Personal agent](explanation/personal-agent.md#chat-context) |
| `` ### Limits `` | [Personal agent](explanation/personal-agent.md#limits) |
| `` ### MCP tools (Drive files) `` | [Personal agent](explanation/personal-agent.md#mcp-tools-drive-files) |
| `` ### Database change `` | [Personal agent](explanation/personal-agent.md#database-change) |
| `` ### Known limits of the agent `` | [Personal agent](explanation/personal-agent.md#known-limits-of-the-agent) |
| `` ### File actions (Phase 5) `` | [Personal agent](explanation/personal-agent.md#file-actions-phase-5) |
| `` ### LMS schedule, submit and announcements (Phase 6) `` | [Personal agent](explanation/personal-agent.md#lms-schedule-submit-and-announcements-phase-6) |
| `` ### Claims without a tool (guard auto-retry) `` | [Personal agent](explanation/personal-agent.md#claims-without-a-tool-guard-auto-retry) |
| `` ### Agent harness and evals (Phase 7) `` | [Personal agent](explanation/personal-agent.md#agent-harness-and-evals-phase-7) |
| `` ## Requirements `` | [README: Prerequisites](../README.md#prerequisites) |
| `` ## Telegram setup `` | [Telegram setup](getting-started/telegram-setup.md), summary in [README: Quick start](../README.md#quick-start-local) |
| `` ### Create the bot with BotFather `` | [Telegram setup](getting-started/telegram-setup.md#create-the-bot-with-botfather) |
| `` ### Find your numeric user ID `` | [Telegram setup](getting-started/telegram-setup.md#find-your-numeric-user-id) |
| `` ## Configuration `` | [Configuration reference](reference/configuration.md), short table in [README: Configuration](../README.md#configuration) |
| `` ## Host preparation `` | [Host preparation](guides/host-preparation.md) |
| `` ### 1. Make sure `notes/` exists `` | [Host preparation](guides/host-preparation.md#1-make-sure-notes-exists) |
| `` ### 2. Create the state folder `` | [Host preparation](guides/host-preparation.md#2-create-the-state-folder) |
| `` ### 3. Locate gerbang-drive's `bridge.db` `` | [Host preparation](guides/host-preparation.md#3-locate-drive-mcp-servers-bridgedb) |
| `` ### 4. Check container names for `DRIVE_MCP_HEALTH_URL` `` | [Host preparation](guides/host-preparation.md#4-check-container-names-for-drive_mcp_health_url) |
| `` ### 5. Prepare the LMS folders (only when LMS is enabled) `` | [Host preparation](guides/host-preparation.md#5-prepare-the-lms-folders-only-when-lms-is-enabled) |
| `` ## Deployment on Coolify `` | [Deploy to Coolify](guides/deploy-coolify.md), summary in [README: Deploy to Coolify](../README.md#deploy-to-coolify) |
| `` ### Manual checklist for follow-up chat and course quiz `` | [Release checklists](operations/release-checklists.md#manual-checklist-for-follow-up-chat-and-course-quiz) |
| `` ### Manual checklist for daily capture and routines `` | [Release checklists](operations/release-checklists.md#manual-checklist-for-daily-capture-and-routines) |
| `` ### Manual checklist for LMS `` | [Release checklists](operations/release-checklists.md#manual-checklist-for-lms) |
| `` ### Manual checklist for the personal agent `` | [Release checklists](operations/release-checklists.md#manual-checklist-for-the-personal-agent) |
| `` ### Manual checklist for vision, naming and upload `` | [Release checklists](operations/release-checklists.md#manual-checklist-for-vision-naming-and-upload) |
| `` ### Manual checklist for the UI overhaul `` | [Release checklists](operations/release-checklists.md#manual-checklist-for-the-ui-overhaul) |
| `` ## Local development `` | [Local development](getting-started/development.md), summary in [README: Quick start](../README.md#quick-start-local) |
| `` ## Security notes `` | [Security notes](explanation/security-notes.md), summary in [README: Security notes](../README.md#security-notes) |
