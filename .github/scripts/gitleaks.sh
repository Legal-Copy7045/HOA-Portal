#!/usr/bin/env bash
# Gitleaks for ci.yml's job "checks" (D57, D-CI-BRUCE), as the standard's gitleaks.yml does it: on a pull
# request the commits BASE..HEAD, with FULL=true every commit. The allowances always come from the default
# branch's .gitleaks.toml, so a pull request cannot allow its own leak. On findings it prints the rule, file,
# line and commit of each (never the secret) and fails.
set -euo pipefail
: "${IMAGE:?}" "${DEFAULT_BRANCH:?}" "${RUNNER_TEMP:?}"
case "$IMAGE" in *@sha256:*) ;; *) echo "::error::the gitleaks image must be pinned by digest"; exit 1 ;; esac
work="$(mktemp -d "$RUNNER_TEMP/gitleaks.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir -m 777 "$work/report"
chmod 755 "$work"
git show "origin/${DEFAULT_BRANCH}:.gitleaks.toml" >"$work/gitleaks.toml"
# This gitleaks version reads only the single [allowlist] table and ignores [[allowlists]] silently.
if grep -q '^[[:space:]]*\[\[allowlists\]\]' "$work/gitleaks.toml"; then
  echo "::error file=.gitleaks.toml::put the allowances in a single [allowlist] table"
  exit 1
fi
# The two ways a change could still allow its own leak: this file, and a comment on the line (below).
if [ -e .gitleaksignore ]; then
  echo "::error file=.gitleaksignore::not used here: allowances go in .gitleaks.toml"
  exit 1
fi
range=()
if [ "${FULL:-}" != true ]; then
  : "${BASE:?}" "${HEAD:?}"
  # A range git cannot read would scan nothing and pass.
  git rev-list --count "$BASE..$HEAD"
  range=(--log-opts="$BASE..$HEAD")
fi
code=0
docker run --rm -v "$PWD:/repo:ro" -v "$work/gitleaks.toml:/config/gitleaks.toml:ro" -v "$work/report:/report" \
  "$IMAGE" git /repo --redact --no-banner --ignore-gitleaks-allow --report-format json --report-path /report/findings.json \
  -c /config/gitleaks.toml "${range[@]}" || code=$?
[ "$code" = 0 ] && exit 0
python3 - "$work/report/findings.json" <<'PY' | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
import json, pathlib, sys

path = pathlib.Path(sys.argv[1])
rows = json.loads(path.read_text()) if path.is_file() and path.stat().st_size else []
print(f"## gitleaks: {len(rows)} finding(s)")
for r in rows[:200]:
    print(f"- {r.get('RuleID')} {r.get('File')}:{r.get('StartLine')} in {str(r.get('Commit', ''))[:12]}")
PY
exit "$code"
