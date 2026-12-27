# Contributing to Gerbang

Thank you for helping. This guide covers setup, checks, and the workflow. By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Report vulnerabilities as described in [SECURITY.md](SECURITY.md), not in public issues.

## Built spec-driven with Kiro

Gerbang is built spec-driven with [Kiro](https://kiro.dev). The specs (requirements, design, tasks) are in [`.kiro/specs/`](.kiro/specs/), one folder per feature, prefixed with the service name (`bot-`, `gateway-`, `drive-`). For a non-trivial change, add or update a spec first:

1. Create `.kiro/specs/<service>-<feature>/` with `requirements.md`, `design.md` and `tasks.md`.
2. Agree on the requirements in the issue or pull request.
3. Implement the tasks, and tick them off in `tasks.md`.

You do not need Kiro to contribute. Plain Markdown specs are fine, and small fixes need no spec.

## Repository layout

| Path | What |
|---|---|
| `services/gateway`, `services/drive`, `services/bot` | The three services, each with its own `requirements*.txt`, `Dockerfile`, tests and docs |
| `tests/` | Repository tests: compose file, env coverage, deploy files |
| `scripts/` | `scan.sh`, link check, compose check, i18n coverage |
| `docs/`, `deploy/` | User documentation and deployment guides |
| `.github/` | Issue forms, pull request template, CI and release workflows |

## Setup

Python 3.12 is the target (the Dockerfiles use it). Keep virtualenvs outside the repository.

```bash
make setup                       # creates ~/.venvs/gerbang/{bot,gateway,drive,root}
# or per service:
python3 -m venv ~/.venvs/gerbang/gateway
~/.venvs/gerbang/gateway/bin/pip install -r services/gateway/requirements.txt -r services/gateway/requirements-dev.txt
```

## Tests

```bash
make test                                    # all services and the root tests
cd services/gateway && ~/.venvs/gerbang/gateway/bin/pytest -q .    # one service
```

Add tests for every change. Tests must not need network access, a real LLM, Telegram or a Moodle site.

## Lint and type check

```bash
make lint        # ruff, configured in ruff.toml (pyflakes errors and a few pycodestyle classes)
make typecheck   # mypy with services/<svc>/mypy.ini
```

mypy runs as a lenient baseline: it ignores missing stubs and does not report the error codes listed at the top of each `mypy.ini`. New code should be fully typed. Fixing a code's findings and removing it from the list is a welcome contribution.

## Secret and privacy scan

Run `scripts/scan.sh` before you open a pull request. It runs [gitleaks](https://github.com/gitleaks/gitleaks) with `.gitleaks.toml`, then checks for emails, IP addresses, long hex or base64 strings and metadata in images.

```bash
GITLEAKS_BIN=/path/to/gitleaks bash scripts/scan.sh
```

You can add your own denylist of personal identifiers (names, domains, IDs). Put it in a file **outside the repository**, with one case-insensitive regular expression per line (`#` starts a comment), and pass it in:

```bash
GERBANG_DENYLIST=$HOME/gerbang-denylist.txt GITLEAKS_BIN=/path/to/gitleaks bash scripts/scan.sh
```

Never commit the denylist, `.env` files, tokens, databases or real user data. Use `example.com`, `192.0.2.0/24` and similar documentation values in docs and tests.

## Code style

- Feature-first structure: keep code for one feature together. Keep modules small and functions focused.
- Clean code: clear names, no dead code, no commented-out code, no personal TODOs. Link an issue instead.
- User-facing text goes through the i18n catalogs (`t(key, **kw)`) with both `en` and `id` entries. Tests check that the catalogs match.
- Sensitive features (LMS grades, assignment submission, writes) stay opt-in and default to off.
- Documentation is in English. Do not use em dashes.

## Commits and pull requests

Use short, imperative commit messages with a type prefix: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`, `ci:`. Example: `fix: reject expired refresh tokens`.

1. Fork, create a branch, make a focused change.
2. Run `make check` and `scripts/scan.sh`.
3. Update the docs and `CHANGELOG.md` (under a new `Unreleased` heading) when behavior or settings change.
4. Open a pull request and fill in the template.

Changes to `.github/workflows/` and `.github/dependabot.yml` need a maintainer with workflow permission. Pin third-party actions to a full commit SHA when you add one.

## Releases

Maintainers tag `vX.Y.Z` on `main`. The release workflow builds and pushes the images to `ghcr.io/anggapuspa/gerbang-{bot,gateway,drive}` and creates a GitHub Release from `docs/releases/RELEASE_NOTES_vX.Y.Z.md`.
