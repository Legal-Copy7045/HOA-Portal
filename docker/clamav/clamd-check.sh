#!/bin/sh
# Health check for the clamav container (replaces the image's clamdcheck.sh,
# B083). Mounted read-only; docker-compose.tunnel.yml runs it every 5 minutes.
#
# 1. clamd answers PING on TCP 3310 (what the image's own check does).
# 2. The daily signatures clamd has loaded are the ones on disk. The image
#    starts freshclam and clamd together: when freshclam's first download
#    lands while clamd is still loading (a minute or more), its "reload" notice
#    finds no socket yet, and clamd's SelfCheck takes its baseline after the
#    load, so it never sees the change. clamd would then scan with the old
#    signatures until the next download. When the loaded version is older
#    than the file on disk, and the file has been there for 2 minutes (so
#    freshclam's own notice had its chance), ask clamd to reload (in place,
#    D26) and say so.
# 3. A reload that never takes (release review R-4): the version a reload
#    was asked for is remembered in a small state file. After 3 requests in
#    a row for the same version on disk without clamd catching up, no more
#    are sent (each one pauses scanning) and the check fails, so the
#    container shows unhealthy and System status reports it. The state is
#    cleared once clamd catches up or the file on disk changes.
set -eu

DB="${CLAMAV_DB_DIR:-/var/lib/clamav}"
STATE="${CLAMD_CHECK_STATE:-/tmp/clamd-check.state}"
SETTLE_SECONDS=120
MAX_RELOADS=3

if [ "$(echo PING | nc localhost 3310)" != "PONG" ]; then
	echo "ERROR: Unable to contact server"
	exit 1
fi

# Loaded: "ClamAV 1.5.5/28204/Mon Dec  7 08:21:03 2026" -> 28204
loaded="$(echo VERSION | nc localhost 3310 | cut -d/ -f2)"

# On disk: the header of daily.cld or daily.cvd, "ClamAV-VDB:<date>:28204:..."
disk=""
newest=0
for f in "$DB/daily.cld" "$DB/daily.cvd"; do
	[ -f "$f" ] || continue
	v="$(head -c 512 "$f" | cut -d: -f3)"
	case "$v" in '' | *[!0-9]*) continue ;; esac
	if [ -z "$disk" ] || [ "$v" -gt "$disk" ]; then
		disk="$v"
		newest="$(stat -c %Y "$f")"
	fi
done

case "$loaded" in '' | *[!0-9]*) loaded="" ;; esac
if [ -n "$disk" ] && [ -n "$loaded" ] && [ "$disk" -gt "$loaded" ] &&
	[ $(($(date +%s) - newest)) -ge "$SETTLE_SECONDS" ]; then
	# How many reloads were already asked for this version on disk.
	asked=0
	if [ -f "$STATE" ] && [ ! -L "$STATE" ]; then
		prev_disk="" prev_asked=""
		read -r prev_disk prev_asked <"$STATE" 2>/dev/null || true
		case "$prev_disk:$prev_asked" in
		*[!0-9:]* | :* | *:) ;;
		*) [ "$prev_disk" = "$disk" ] && asked="$prev_asked" ;;
		esac
	fi
	if [ "$asked" -ge "$MAX_RELOADS" ]; then
		echo "ERROR: clamd still has daily $loaded loaded after $asked reload requests for daily $disk on disk; restart the scanner"
		exit 1
	fi
	echo RELOAD | nc localhost 3310 >/dev/null || true
	asked=$((asked + 1))
	rm -f "$STATE" 2>/dev/null || true
	(umask 077 && printf '%s %s\n' "$disk" "$asked" >"$STATE") 2>/dev/null || true
	echo "Clamd is up; daily $loaded loaded, $disk on disk: reload requested ($asked of $MAX_RELOADS)"
	exit 0
fi
if [ -n "$loaded" ] && { [ -z "$disk" ] || [ "$disk" -le "$loaded" ]; }; then
	rm -f "$STATE" 2>/dev/null || true
fi

echo "Clamd is up (daily ${loaded:-unknown})"
exit 0
