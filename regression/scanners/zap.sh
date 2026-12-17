#!/usr/bin/env bash
# ZAP's baseline scan (passive) for the weekly scan (.github/workflows/weekly-scan.yml), run inside the pinned
# zap-stable image. A script file, not an inline "bash -c '...'": the runner splits a Docker step's args on spaces
# and does not keep single-quoted text together (the first by-hand run, 2026-12-17, ran no scanner).
#   zap.sh anon    signed out
#   zap.sh board   signed in as a board member (SCAN_COOKIE goes in each request's Cookie header via ZAP's replacer)
# -I: warnings do not fail the scan (the report decides the colour). Exit 3 means ZAP itself failed; then no report
# is kept, so the result says the scanner did not run. Always exits 0 (the step is continue-on-error anyway).
set -u
pass="${1:?anon or board}"
out="$GITHUB_WORKSPACE/regression/out/scan"
report="zap-$pass.json"
# The runner sets HOME to its own folder (/github/home), which the image's zap user cannot write; ZAP keeps its
# plan (zap.yaml) and settings in HOME (the second by-hand run, 2026-12-17: Permission denied).
export HOME=/home/zap
mkdir -p /zap/wrk
cd /zap || exit 0
case "$pass" in
  anon)
    zap-baseline.py -t "$SCAN_URL" -m 3 -T 15 -I -s -J "$report"
    ;;
  board)
    r="-config replacer.full_list(0)"
    zap-baseline.py -t "$SCAN_URL/" -m 3 -T 15 -I -s -J "$report" \
      -z "$r.description=board $r.enabled=true $r.matchtype=REQ_HEADER $r.matchstr=Cookie $r.regex=false $r.replacement=$SCAN_COOKIE"
    ;;
  *)
    echo "zap.sh: unknown pass $pass" >&2
    exit 0
    ;;
esac
rc=$?
echo "ZAP ($pass) finished with exit code $rc."
if [ "$rc" -lt 3 ] && [ -f "/zap/wrk/$report" ]; then
  cp "/zap/wrk/$report" "$out/"
fi
exit 0
