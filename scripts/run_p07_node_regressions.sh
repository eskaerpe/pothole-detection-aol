#!/usr/bin/env bash
# P07 client-side regression suite. Run from the candidate root; exits non-zero on any failure.
set -euo pipefail
cd "$(dirname "$0")/.."
node tests/p07_save_attempt_race_test.cjs
node tests/p07_attempt_poll_race_test.cjs
node tests/p07_409_recovery_test.cjs
node tests/p07_evidence_race_test.cjs
node tests/p07_pagination_test.cjs
node --check app/static/admin.js
echo "p07 node regressions: all passed"
