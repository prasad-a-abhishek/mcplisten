#!/usr/bin/env bash
# mcplisten pre-push quality gate (Invariant 23).
#
# Refuses `git push` unless:
#   1. README.md, LICENSE, QA_REPORT.md exist
#   2. QA_REPORT.md's last non-empty line is exactly "VERDICT: SHIP"
#   3. QA_REPORT.md contains "tests_passing: true"
#   4. Working tree is clean
#   5. The full pytest suite is green
#   6. Cross-check tests_total between QA_REPORT and README
#   7. Secret scan is clean
#
# Install: `ln -sf ../../.pre-push-gate.sh .git/hooks/pre-push`
# (matches the repo-factory root gate; this is a self-contained copy.)

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
QA_REPORT="$REPO_ROOT/QA_REPORT.md"

die() { echo "✗ pre-push gate: $1" >&2; exit 1; }

echo "[gate] Checking required artifacts..." >&2

# 1. QA_REPORT.md exists
[ -f "$QA_REPORT" ] || die "QA_REPORT.md missing (Contract: Honest pillar)"

# 2. Last non-empty line is exactly 'VERDICT: SHIP'
LAST=$(grep -v '^[[:space:]]*$' "$QA_REPORT" | tail -1 | tr -d '\r')
[ "$LAST" = "VERDICT: SHIP" ] || die "last line is '$LAST', not 'VERDICT: SHIP' (Contract: Honest pillar)"

# 3. tests_passing: true present
grep -Eq '^tests_passing:[[:space:]]*true' "$QA_REPORT" || die "no 'tests_passing: true' in QA_REPORT (Contract: Proven pillar)"

# 4. Working tree clean
git -C "$REPO_ROOT" diff --quiet HEAD || die "working tree dirty (QA verdict stale)"

# 5. README.md exists & non-empty
[ -s "$REPO_ROOT/README.md" ] || die "README.md missing or empty (Contract: Useful pillar)"

# 6. LICENSE present
[ -f "$REPO_ROOT/LICENSE" ] || [ -f "$REPO_ROOT/LICENSE.md" ] || die "LICENSE missing (Contract: Honest pillar)"

# 7. Cross-check tests_total between QA_REPORT and README (Honest pillar)
QA_N=$(grep -oE 'tests_total:[[:space:]]*[0-9]+' "$QA_REPORT" | grep -oE '[0-9]+' | head -1 || echo "")
RM_N=$(grep -oE '[0-9]+ tests?' "$REPO_ROOT/README.md" 2>/dev/null | head -1 | grep -oE '[0-9]+' || echo "")
if [ -n "$QA_N" ] && [ -n "$RM_N" ] && [ "$QA_N" != "$RM_N" ]; then
  die "README claims '$RM_N tests' but QA says tests_total=$QA_N (Contract: Honest pillar)"
fi

echo "  README ✓" >&2
echo "  LICENSE ✓" >&2
echo "  QA_REPORT.md ✓" >&2
echo "  tests_passing=true" >&2

# 8. Run pytest (must pass before push)
echo "[gate] Running pytest..." >&2
if ! python3 -m pytest tests/ -q --tb=line >/dev/null 2>&1; then
    die "pytest failed (Contract: Proven pillar)"
fi
echo "  pytest ✓" >&2

# 9. Secret scan
echo "[gate] Scanning for secrets..." >&2
if git grep -nE 'ghp_|pypi-AgEI|npm_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16}|Bearer ey[A-Za-z0-9._-]+|BEGIN PRIVATE KEY' -- ':!*.md' ':!LICENSE' ':!QA_REPORT.md' ':!scripts/' ':!.pre-push-gate.sh' >/dev/null 2>&1; then
    die "secret pattern found in source"
fi
echo "  no secrets ✓" >&2

# Emit the final-success literal the contract expects
echo "VERDICT: SHIP"
exit 0