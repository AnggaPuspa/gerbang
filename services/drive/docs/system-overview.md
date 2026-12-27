## Second Brain system overview

```mermaid
flowchart LR
    U([You]) -->|chat, files, voice| TG[Telegram]
    TG --> BOT[gerbang-bot]
    BOT -->|"/upload, MCP tools, create_preview_link"| DMCP[gerbang-drive]
    BOT -->|"mounted notes and _lms"| DRIVE[(Drive data folder)]
    DMCP <-->|read and write files| DRIVE
    DMCP -->|auto-ingest| HS[(Hindsight)]
    BOT -->|"recall, reflect, retain (append only)"| HS
    AI["AI clients: ChatGPT, Cursor, Kiro, other MCP clients"] -->|"OAuth or static key"| GW[gerbang-gateway]
    GW -->|MCP proxy| HS
    AI -.->|"MCP, bearer token"| DMCP
```

Second Brain is a personal knowledge system built from three services. The `gerbang-bot` repo is the Telegram front end: it captures notes, files and voice messages, syncs LMS data, and answers questions from memory. The `gerbang-drive` repo exposes the Drive data folder as MCP tools and a file preview web app, and it ingests notes and LMS files into Hindsight. The `gerbang-gateway` repo puts OAuth 2.1 and static bearer keys in front of the Hindsight MCP endpoint so AI clients can read and write memory. Files and notes land in the Drive folder, are ingested into Hindsight, and are then read by the bot and by AI clients.

**You are here:** `gerbang-drive` - the Gerbang Drive MCP server, file preview web app, and auto-ingest bridge into Hindsight.

## Role of this repository

`gerbang-drive` is one Python container with two jobs. The live MCP server gives AI clients and the bot access to the Drive data folder (read-only by default, optional write tools and `/upload`, plus signed preview links under `/p/`). The auto-ingest watcher sends `.md`, `.txt`, `.pdf` and `.docx` files from `notes/`, `courses/_lms/` and allowlisted `projects/<bank>/` folders into Hindsight and deletes the documents of removed files. See the [auto-ingest rules](reference/auto-ingest.md).

## Related repositories

- `gerbang-bot`: the Telegram front end. It uploads attachments through `/upload`, requests preview links, and writes the LMS snapshot that the LMS tools read.
- `gerbang-gateway`: the authentication gateway between AI clients and Hindsight.

Back to the [documentation index](README.md) or the [README](../README.md).
