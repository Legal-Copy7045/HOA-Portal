#!/usr/bin/env bash
# The last step of a job that runs in a container on the owner's PC: removes what the actions
# unpacked and left in the runner's temporary folder (setup-python leaves a whole copy of Python
# each time, in a folder with a random name). The container's files belong to root, so the runner
# can't clear them at its next job. One job runs on a runner at a time, so what an earlier,
# killed run left goes too (issue #864).
set -euo pipefail
temp="${RUNNER_TEMP:?}"
[ -d "$temp" ] && [ "$temp" != / ] || exit 0
hex='[0-9a-f]'
four="$hex$hex$hex$hex"
find "$temp" -mindepth 1 -maxdepth 1 \( -type d -o -type f \) \
  -name "$four$four-$four-$four-$four-$four$four$four" -exec rm -rf -- {} +
