#!/bin/sh
# Nuclei for the weekly scan (.github/workflows/weekly-scan.yml), run inside the pinned nuclei image (busybox sh).
# A script file, not an inline "sh -c '...'": the runner splits a Docker step's args on spaces and does not keep
# single-quoted text together (the first by-hand run, 2026-12-17, ran no scanner).
# HTTP templates only (-pt http; no code, headless, file, DNS or network templates), from the pinned commit fetched
# by the step before; no out-of-band interaction server (-ni), no template update (-duc); denial-of-service and
# fuzzing templates left out; info-only findings left out; at most 50 requests a second. When nuclei fails, no
# report is kept, so the result says the scanner did not run. Always exits 0.
set -u
out="$GITHUB_WORKSPACE/regression/out/scan"
if nuclei -u "$SCAN_URL" -t "$GITHUB_WORKSPACE/regression/out/scan-templates/http" \
  -pt http -ni -duc -es info -etags dos,fuzz,fuzzing \
  -rl 50 -c 10 -timeout 10 -nc -silent -jsonl -o "$out/nuclei.jsonl"; then
  touch "$out/nuclei.jsonl"
  echo "Nuclei finished."
else
  echo "Nuclei failed (exit $?); no report kept." >&2
  rm -f "$out/nuclei.jsonl"
fi
exit 0
