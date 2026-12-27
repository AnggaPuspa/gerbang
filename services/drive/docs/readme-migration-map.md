# README migration map

Where each heading of the previous (Indonesian) README went. The README is now English and short. Reference content moved to `docs/`.

| Old heading | New location |
|---|---|
| `# Gerbang Drive ↔ Hindsight MCP Bridge` (intro, two things the container runs) | [README: How it works](../README.md#how-it-works) |
| `## Struktur` | [Code structure](reference/structure.md) |
| `## Tools MCP` | [MCP tools](reference/mcp-tools.md#drive-tools) |
| `### Tools LMS (read-only)` | [MCP tools: LMS tools](reference/mcp-tools.md#lms-tools-read-only) |
| Access rules list (under Tools LMS) | [MCP tools: Access rules](reference/mcp-tools.md#access-rules) |
| `## Tools tulis (opsional, default mati)` | [Write tools](reference/write-tools.md) |
| `## Upload file biner (/upload)` and `### Kontrak`, `### Batas dan pemeriksaan`, `### Bentrok nama`, `### Keamanan`, `### Memanggil dari bot`, `### Interaksi dengan auto-ingest` | [Binary upload](reference/binary-upload.md) |
| `## Pratinjau file (create_preview_link dan /p/)` and `### Kontrak tool`, `### Ekstensi yang didukung`, `### Pesan ToolError`, `### Rute publik /p/`, `### Keamanan`, `### Deploy`, `### Belum terverifikasi` | [File preview](reference/file-preview.md) |
| `## Aturan auto-ingest` | [Auto-ingest rules](reference/auto-ingest.md) |
| `## Konfigurasi` | [Configuration reference](reference/configuration.md), short table in [README: Configuration](../README.md#configuration) |
| `## Menjalankan lokal` | [Development](getting-started/development.md#run-locally), summary in [README: Quick start](../README.md#quick-start-local) |
| `## Tes` | [Development: Tests](getting-started/development.md#tests) |
| `## Deploy ke Coolify` | [Deploy to Coolify](guides/deploy-coolify.md), summary in [README: Deploy to Coolify](../README.md#deploy-to-coolify) |
| `### Mengaktifkan mode tulis` | [Enable write mode](guides/enable-write-mode.md) |
| `## Menghubungkan klien MCP` | [Connect MCP clients](guides/connect-clients.md), summary in [README: Usage](../README.md#usage-connect-clients) |
| `## Troubleshooting` | [Troubleshooting](operations/troubleshooting.md), summary in [README: Troubleshooting](../README.md#troubleshooting) |

New sections without an old counterpart: [System overview](system-overview.md), [Documentation index](README.md), [README: Features](../README.md#features), [README: Prerequisites](../README.md#prerequisites), [README: Security notes](../README.md#security-notes).

Placeholders: the compose file contains a Coolify service UUID and the random-suffix Hindsight hostname and network. The docs write them as `<service-uuid>`, `<hindsight-container-name>` and `<hindsight-network>`.
