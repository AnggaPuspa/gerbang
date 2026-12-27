# System overview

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

**You are here:** `gerbang-bot` - the Telegram front end that captures notes and answers from memory.

## What the bot does in this system

The bot talks to Telegram by long polling. It writes notes to `notes/` (mounted writable), reads the Drive read-only for file sending, and calls gerbang-drive for uploads (`/upload`), MCP tools and preview links. It reads Hindsight for `/ask` and the agent memory tools. The agent also has an append-only `memory_retain` tool, so the bot is not strictly read-only toward Hindsight. See [Security notes](explanation/security-notes.md) and [Personal agent](explanation/personal-agent.md).
