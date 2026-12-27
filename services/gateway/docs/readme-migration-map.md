# README migration map

Where each heading of the previous (Indonesian) README went. The README is now English and short. Reference content moved to `docs/`.

| Old heading | New location |
|---|---|
| `# Second Brain MCP Gateway` (intro) | [README](../README.md) (title, summary, [How it works](../README.md#how-it-works)) |
| `## Arsitektur` (diagram) | [README: How it works](../README.md#how-it-works) (now a Mermaid diagram) |
| `## Arsitektur` (endpoint table) | [Endpoints](reference/endpoints.md) |
| `## Environment variable` | [Configuration reference](reference/configuration.md), short table in [README: Configuration](../README.md#configuration) |
| `## Model keamanan` | [Security model](explanation/security-model.md) |
| `## Deploy di Coolify` | [Deploy to Coolify](guides/deploy-coolify.md), summary in [README: Deploy to Coolify](../README.md#deploy-to-coolify) |
| `## Tampilan halaman OAuth` (design, assets, CSP, logo) | [OAuth pages](explanation/oauth-pages.md) |
| `## Tampilan halaman OAuth` (change font, change logo, visual check) | [Customize the OAuth pages](guides/customize-oauth-pages.md) |
| `## Tampilan halaman OAuth` (CSP troubleshooting) | [Troubleshooting](operations/troubleshooting.md#pages-render-without-styles-or-fonts) |
| `## Mencabut akses` | [Revoking access](guides/revoke-access.md), summary in [README: Revoking access](../README.md#revoking-access) |
| `## Menghubungkan ChatGPT` | [Connect clients](guides/connect-clients.md#chatgpt), summary in [README: Usage](../README.md#usage-connect-clients) |
| `## Risiko sisa` | [Residual risks](explanation/residual-risks.md) |
| `## Belum terverifikasi` | [Unverified items](explanation/unverified.md) |
| `## Pengembangan` | [Development](getting-started/development.md) |

New sections without an old counterpart: [Quick start](../README.md#quick-start-local), [Troubleshooting](../README.md#troubleshooting), [Documentation index](README.md), [System overview](system-overview.md).
