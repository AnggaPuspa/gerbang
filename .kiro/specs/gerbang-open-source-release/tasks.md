# Tasks: Gerbang open source release

- [x] 0. Plan: requirements, design, tasks, research notes
- [x] 1. Baseline import and sanitization
  - [x] 1.1 Export the three repositories into `services/`
  - [x] 1.2 Build the private denylist
  - [x] 1.3 Copy Kiro specs with service prefix, write `.kiro/README.md`
  - [x] 1.4 Sanitize code, tests, docs, specs, fixtures, and assets
  - [x] 1.5 Rebrand the gateway UI and add `GERBANG_BRAND_NAME`
  - [x] 1.6 Add `scripts/scan.sh`, `scripts/scan_checks.py`, `.gitleaks.toml`
  - [x] 1.7 Run all three test suites and commit
- [ ] 2. Generalize: timezone, language catalogs, LMS and Drive switches, AI provider config
- [ ] 3. Safe defaults: read-only gateway allowlist, grades and submit off
- [ ] 4. Deploy: root Compose with Hindsight, health checks, Coolify and reverse proxy examples
- [ ] 5. Docs, community files, CI workflows, release notes, tag `v0.1.0`
