# Architecture

Gerbang is three small services around the official [Hindsight](https://github.com/vectorize-io/hindsight) memory server. All of them share one Docker network (`gerbang`). Only the gateway is meant to be reachable from outside, through your reverse proxy.

```mermaid
flowchart LR
    subgraph Clients
        C1[ChatGPT / Claude / other MCP client]
        C2[Cursor, Kiro, scripts]
        T[Telegram]
    end
    RP[Your reverse proxy<br/>TLS and domain]
    subgraph "docker compose (network: gerbang)"
        GW[gateway<br/>OAuth 2.1, tool policy]
        HS[(hindsight<br/>official image, embedded Postgres)]
        DR[drive<br/>profile: drive]
        BOT[bot<br/>profile: bot]
        VOL[(drive-data volume<br/>notes, courses, files)]
    end
    LMS[Moodle, optional]
    LLM[LLM provider]

    C1 -->|OAuth| RP --> GW
    C2 -->|static key| RP
    GW -->|MCP + tenant key| HS
    GW -.->|LMS tools, optional| DR
    DR -->|ingest| HS
    DR --- VOL
    BOT --- VOL
    BOT -->|recall, retain| HS
    BOT -->|MCP tools| DR
    T <-->|polling| BOT
    BOT -.-> LMS
    DR -.-> LMS
    HS --> LLM
    BOT --> LLM
```

## Services

| Service | Role | Port | State |
|---|---|---|---|
| `hindsight` | Memory server (retain, recall, reflect). Official image `images.hindsight.ai/hindsight`. | 8888 API, 9999 UI (UI bound to 127.0.0.1) | `hindsight-data` volume (embedded Postgres) |
| `gateway` | OAuth 2.1 authorization server and token protected MCP proxy in front of Hindsight. Filters tools, rate limits, audits calls. | 8000 (bound to 127.0.0.1) | `gateway-state` volume (SQLite: clients, tokens) |
| `drive` | MCP server over a mounted folder: list, read, search, preview links, optional writes, auto-ingest into Hindsight, optional live LMS tools. | 8000 (bound to 127.0.0.1 as 8001) | `drive-data` (the folder), `drive-state` (ingest bookkeeping) |
| `bot` | Telegram bot: captures notes, voice and photos, answers from memory, reminders. Polls Telegram, so it has no port. | none | `bot-state` volume (SQLite) |

## Data flow

1. **Capture.** You send a note to the bot. It writes a Markdown file into `notes/` in the drive volume.
2. **Ingest.** The drive service notices the file and sends it to Hindsight, into the bank named after the top-level folder (`notes`, `courses`, or a `projects/<bank>` you list).
3. **Recall.** An AI client calls `recall` or `reflect` through the gateway. The gateway checks the token and the tool policy, then forwards the call to Hindsight with the tenant API key. The key never reaches the client.

## Trust boundaries

- Internet to gateway: OAuth 2.1 or a static key, the tool allowlist, rate limits.
- Gateway to Hindsight: the shared tenant API key, on the private compose network.
- Hindsight needs an LLM provider; that is the only outbound dependency of the memory path.
- Drive is a plain folder. There is no Google Drive integration in Gerbang. Sync tools such as Syncthing or FileBrowser can fill the folder.

See [Security model](security.md). Per-service designs: [gateway](../services/gateway/docs/system-overview.md), [drive](../services/drive/docs/system-overview.md), [bot](../services/bot/docs/system-overview.md).
