#!/usr/bin/env bash
# Pre-release scan: gitleaks (tree and git history), private denylist, email/IP, entropy, binary metadata.
# Usage: GERBANG_DENYLIST=/path/to/denylist.txt scripts/scan.sh
# GERBANG_DENYLIST is a file of PCRE patterns (one per line, case-insensitive, '#' comments).
# It must live outside the repository. Without it the denylist step is skipped with a warning.
set -u
cd "$(dirname "$0")/.."
GITLEAKS="${GITLEAKS_BIN:-gitleaks}"
fail=0

step() { printf '\n== %s\n' "$1"; }

step "gitleaks (working tree, no git)"
"$GITLEAKS" detect --source . --no-git -c .gitleaks.toml --redact || fail=1

if git rev-parse --git-dir >/dev/null 2>&1 && git rev-parse HEAD >/dev/null 2>&1; then
  step "gitleaks (git history)"
  "$GITLEAKS" detect --source . -c .gitleaks.toml --redact || fail=1
fi

step "regex checks (denylist, email, IP, hex/base64, metadata)"
python3 scripts/scan_checks.py "${GERBANG_DENYLIST:-}" || fail=1

if git rev-parse HEAD >/dev/null 2>&1; then
  step "commit identities"
  git log --format='%an <%ae> | %cn <%ce>' | sort -u
fi

if [ "$fail" -ne 0 ]; then echo; echo "SCAN FAILED"; exit 1; fi
echo; echo "SCAN OK"
