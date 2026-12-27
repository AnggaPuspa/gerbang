# Research notes for the Gerbang open source release

Only pages that were fetched and read while preparing phase 0 and 1 are cited. Topics without a
fetched source are marked as such so nobody mistakes them for researched facts.

## Sources read

| Topic | Source | What was used |
| --- | --- | --- |
| Making a private repo public | [GitHub Docs: Setting repository visibility](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility) | Going public exposes the code and Actions logs to everyone, anyone can fork, stars reset. Basis for the decision to publish a new repo with a clean history instead of flipping the old one. |
| GHCR publishing | [GitHub Docs: Publishing and installing a package with GitHub Actions](https://docs.github.com/en/packages/managing-github-packages-using-github-actions-workflows/publishing-and-installing-a-package-with-github-actions) | Use `GITHUB_TOKEN`, not a personal token. Job permissions `contents: read` and `packages: write`. `docker/login-action`, `docker/metadata-action`, `docker/build-push-action` flow. GitHub recommends pinning third-party actions to a commit SHA. |
| License | [choosealicense.com: MIT](https://choosealicense.com/licenses/mit/) | MIT is short and permissive. Conditions: keep the copyright and license notice. No warranty, no liability. No patent grant, which is accepted for this project (see the decision below). |
| Code of conduct | [Contributor Covenant 2.1](https://www.contributor-covenant.org/version/2/1/code_of_conduct/) | Text to adopt, with the enforcement contact filled in. Attribution line must be kept. |
| Changelog | [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) | `CHANGELOG.md`, newest first, ISO dates, `Unreleased` section, change types Added/Changed/Deprecated/Removed/Fixed/Security. |
| Hindsight deployment | [Hindsight README (main)](https://raw.githubusercontent.com/vectorize-io/hindsight/main/README.md) | Docker quick start uses image `images.hindsight.ai/hindsight:latest`, ports 8888 (API) and 9999 (UI), volume at `/home/hindsight/.pg0`, LLM key via `HINDSIGHT_API_LLM_API_KEY`, provider via `HINDSIGHT_API_LLM_PROVIDER`. MIT licensed. The README also documents a docker-compose variant with external PostgreSQL. |
| Coolify with Compose | [Coolify docs: Docker Compose](https://coolify.io/docs/knowledge-base/docker/compose) | `${VAR:?}` makes a variable required. `${VAR:-default}` sets a default. Host paths of short-syntax volumes may use variables, container paths must not. Health checks must be defined in the Compose service. Coolify sets `restart: unless-stopped` when none is given. |

## Decisions

- **New repository, new history.** The old private repositories contain personal data in their history. Publishing a fresh repository from an export of `HEAD` (no history) is the only way to guarantee that history is clean. The old repositories stay untouched.
- **License: MIT.** The Hindsight project is MIT licensed (README above), the MCP ecosystem is permissive, and MIT is the simplest option for a self-hosted tool. Apache-2.0 adds a patent grant, but no source read here gave a strong reason to prefer it, so the PRD default (MIT) stands.
- **Monorepo.** One clone and one `docker compose up`. Each service keeps its own `Dockerfile`, requirements, and tests under `services/<name>` so images and CI jobs stay independent.
- **Secret scanning.** gitleaks release binary v8.30.1 (checksum verified against the release `checksums.txt`) is run on the tree and on git history. `.gitleaks.toml` extends the default rules and adds project rules. No page about gitleaks configuration could be fetched in this step (the GitHub page returned no readable content), so the rule syntax was verified by running the scanner, not from documentation.
- **Hindsight image (verified in phase 4).** Image `images.hindsight.ai/hindsight`, pinned to tag `1.4.1` (the tag list was read from the registry API at `https://images.hindsight.ai/v2/hindsight/tags/list`, tag `1.4.1` resolves, `v1.4.1` does not; the GitHub release `v1.4.1` is the latest). Ports 8888 (API) and 9999 (control plane UI), data at `/home/hindsight/.pg0` (embedded Postgres), `HINDSIGHT_API_LLM_PROVIDER`, `HINDSIGHT_API_LLM_API_KEY`, `HINDSIGHT_API_LLM_MODEL`, `HINDSIGHT_API_LLM_BASE_URL`, and API key auth through `HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension` plus `HINDSIGHT_API_TENANT_API_KEY`. Sources: [README](https://raw.githubusercontent.com/vectorize-io/hindsight/main/README.md), [configuration docs](https://hindsight.ai/oss/developer/configuration), [external-pg compose example](https://github.com/vectorize-io/hindsight/tree/main/docker/docker-compose/external-pg), [standalone Dockerfile and start-all.sh](https://github.com/vectorize-io/hindsight/tree/main/docker/standalone). `/health` is the API health URL used by the image start script. Not verified: whether `/health` needs the API key when auth is on (the compose check accepts any status below 500), and whether `python` is on the path inside the image (the standalone Dockerfile puts `/app/api/.venv/bin` first).
- **Coolify compose behavior (phase 4).** Source: [Coolify Docker Compose docs](https://coolify.io/docs/knowledge-base/docker/compose). Domains are added per service in the UI with the internal port (`https://host:8000`), `${VAR:?}` marks required variables, host paths of volumes may use variables but container paths may not, health checks come from the compose file, and `ports:` bypasses proxy routing.

## Not researched from a fetched source

- GitHub secret scanning and push protection behavior.
- Monorepo layout conventions for multi-service Docker projects.
- README structure of popular self-hosted projects.
- GHCR package visibility defaults for a first publish (the first image must be made public in the package settings, to be checked at release time).
