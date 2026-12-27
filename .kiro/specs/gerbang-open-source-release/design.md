# Design: Gerbang open source release

## Approach

Export `HEAD` of each private repository with `git archive` (no history, no untracked files), place the
exports in a new monorepo, sanitize with a repeatable script, then verify with scans and tests.
The old repositories are read-only inputs.

## Layout

```
gerbang/
  services/{bot,gateway,drive}/   own Dockerfile, requirements, tests
  deploy/                         extra compose examples (reverse proxy), Coolify guide
  docs/                           user docs and docs/project/research.md
  scripts/                        scan.sh, scan_checks.py
  .kiro/{specs,steering,hooks}    spec-driven history
  .github/{workflows,ISSUE_TEMPLATE}
  README.md LICENSE CONTRIBUTING.md CODE_OF_CONDUCT.md SECURITY.md CHANGELOG.md .env.example docker-compose.yml .gitleaks.toml
```

Python package names inside services (`app`, `gateway`) stay as they are. Renaming them would touch
about 3,000 tests for no user benefit. Images, titles, and docs use the Gerbang names.

## Sanitization

- A private script applies ordered, case-aware replacements for each category (owner name, domains, campus, course names and codes, bank and folder names, hosts, IDs). It reports counts only.
- The denylist of real identifiers lives outside the repository and is passed to `scripts/scan.sh` through `GERBANG_DENYLIST`.
- Vendored third-party code, fonts, and images are not rewritten. Binary assets with personal content are removed or regenerated.
- Fake secrets in tests use low-entropy placeholders that do not look like provider keys.
- Kiro spec IDs are replaced with deterministic new UUIDs so each spec keeps one consistent ID.

## Scanning

`scripts/scan.sh` runs gitleaks on the tree and on history with `.gitleaks.toml` (default rules plus
Telegram token, Moodle token, private key, owner password hash, and bearer rules), then
`scripts/scan_checks.py` for denylist, email, IP, entropy candidates, and image/PDF metadata. The only
allowlist is the vendored viewer libraries for the entropy rule `generic-api-key`.

## Rebrand of the gateway UI

The OAuth pages use a neutral gate logo, the system font stack, and the product name from
`GERBANG_BRAND_NAME` (default `Gerbang`). No third-party fonts are shipped.

## Later phases

Timezone and language settings, LMS and Drive switches, AI provider presets, root Compose and deploy
guides, CI, and the release come after this baseline. Each is a separate commit.
