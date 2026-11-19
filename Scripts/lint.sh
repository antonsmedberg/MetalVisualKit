#!/bin/bash
set -euo pipefail
root=$(git rev-parse --show-toplevel)
cd "${root}"
status=0
swiftlint lint --quiet --baseline .swiftlint-baseline.json || status=1
python3 scripts/lint/known.py ruff -- ruff check --output-format concise . || status=1
git ls-files -z '*.bash' '*.c' '*.cc' '*.cjs' '*.cpp' '*.cs' '*.css' '*.cts' '*.dart' '*.go' '*.h' '*.hpp' '*.java' '*.js' '*.jsx' '*.kt' '*.kts' '*.less' '*.m' '*.metal' '*.mjs' '*.mm' '*.mts' '*.py' '*.rs' '*.scss' '*.sh' '*.ts' '*.tsx' '*.zsh' | python3 scripts/lint/known.py scan --files0 -- python3 scripts/lint/scan.py || status=1
exit "${status}"
