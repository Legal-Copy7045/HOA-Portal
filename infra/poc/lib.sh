# Small helpers shared by the POC scripts. Sourced, never run; bash builtins
# only, so no value passed to them ever appears on a command line (ps, /proc).
# The cloudflared network helpers at the end (D91) call docker, with container
# and network names only. core/tests/test_infra_scripts.py runs each one.

# The address of the drill's own, empty file store (the scratch SeaweedFS).
DRILL_STORE_ENDPOINT="http://seaweedfs:8333"
DRILL_STORE_BUCKET="hoa-restore-drill"

# scratch_store_ok <drill endpoint> <drill bucket> <live endpoint> <live bucket>
# Succeeds only when the drill would write to its own scratch store: exactly
# the drill endpoint and bucket, and never the live endpoint and bucket.
scratch_store_ok() {
  local endpoint="$1" bucket="$2" live_endpoint="$3" live_bucket="$4"
  if [ "$endpoint" != "$DRILL_STORE_ENDPOINT" ] || [ "$bucket" != "$DRILL_STORE_BUCKET" ]; then
    echo "The drill's file store is $endpoint (bucket $bucket), not its own scratch store." >&2
    return 1
  fi
  if [ "$endpoint" = "$live_endpoint" ] && [ "$bucket" = "$live_bucket" ]; then
    echo "The drill's file store is the live one." >&2
    return 1
  fi
  return 0
}

# file_count <Exported|Imported>: read command output on stdin and print N
# from the last "<Verb> N files." line; fails when there is none.
file_count() {
  local verb="$1" line found=""
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ "$line" =~ (^|[^A-Za-z])${verb}\ ([0-9]+)\ files\. ]]; then
      found="${BASH_REMATCH[2]}"
    fi
  done
  [ -n "$found" ] || return 1
  printf '%s\n' "$found"
}

# counts_match <expected> <actual> <what>: fail loudly unless equal.
counts_match() {
  local expected="$1" actual="$2" what="$3"
  if ! [[ "$expected" =~ ^[0-9]+$ && "$actual" =~ ^[0-9]+$ ]] || [ "$expected" -ne "$actual" ]; then
    echo "$what: expected ${expected:-?} files, got ${actual:-?}." >&2
    return 1
  fi
  return 0
}

# --- Editing .env safely (0.43.0) ------------------------------------------------
# Every guided set-*.sh script changes .env only through these helpers:
#
#   backup="$(env_backup .env smtp2go)"        # .env.before-smtp2go, mode 600
#   env_update .env KEY1 "$v1" KEY2 "$v2"     # only these keys, in place
#   ...check...
#   env_restore_keys .env "$backup" KEY1 KEY2  # on failure: only these keys back
#   env_discard_backup "$backup"              # on success: shredded
#
# env_update rewrites the file once: each named key's first line is replaced
# where it stands (repeats of it dropped, keys not there appended), every
# other line is kept byte for byte (comments, blank lines, other scripts'
# settings, a missing final newline is added), the file keeps its owner and
# group and is mode 600. A failed check never restores the whole old file:
# that would undo whatever changed in .env since (another script's settings,
# a fixed EMAIL_ password) - how an earlier bounce-mailbox run broke email.
# printf and read are builtins, so no value (a secret) reaches another
# process's command line, and backslashes are written unchanged.

# env_key_ok <key>: a plain upper-case variable name.
env_key_ok() {
  [[ "$1" =~ ^[A-Z][A-Z0-9_]{0,63}$ ]]
}

# env_write_ok <file> <new copy> <1 when a write failed>: a copy that could not
# be written whole (a full disk) is removed and never replaces the file.
env_write_ok() {
  [ "$3" -eq 0 ] && return 0
  rm -f "$2"
  echo "The settings could not be written (is the disk full?); $(basename "$1") is unchanged." >&2
  return 1
}

# root_lock_file <name> <path>: the lock file for <name> about <path>, in a folder only root
# can open. A lock on the portal's own folder could be held by any local account that may
# read it, which would keep updates and settings changes waiting. Run without root (tests),
# it is that folder itself.
root_lock_file() {
  local dir="${HOA_LOCK_DIR:-/run/hoa-portal-locks}" key file
  if [ "$EUID" -ne 0 ]; then printf '%s' "$2"; return 0; fi
  if [ -L "$dir" ] || ! mkdir -p "$dir" || ! chown 0:0 "$dir" || ! chmod 700 "$dir"; then
    echo "The lock folder $dir could not be made." >&2
    return 1
  fi
  key="$(readlink -f "$2" | sha256sum | cut -c1-16)"
  file="$dir/$1-$key"
  [ -e "$file" ] || (umask 077; : >>"$file") || return 1
  printf '%s' "$file"
}

# env_locked <function> <file> [...]: the function while no other script rewrites the
# same .env, so neither loses the other's keys. The lock goes with this process.
env_locked() {
  local fn="$1" fd rc=0 file
  shift
  file="$(root_lock_file settings "$(dirname "$1")")" || return 1
  exec {fd}<"$file" || return 1
  if flock -w "${ENV_LOCK_SECONDS:-60}" "$fd"; then
    "$fn" "$@" || rc=$?
  else
    echo "Another script is changing $(basename "$1"); try again in a minute. Nothing was changed." >&2
    rc=1
  fi
  exec {fd}<&-
  return "$rc"
}

# env_update <file> <key> <value> [<key> <value> ...]
env_update() {
  [ -f "${1:-}" ] || { echo "env_update: ${1:-} does not exist." >&2; return 1; }
  env_locked env_update_now "$@"
}
env_update_now() {
  local file="$1" line key i n found tmp bad=0
  shift
  if [ $(( $# % 2 )) -ne 0 ] || [ $# -eq 0 ]; then
    echo "env_update: give key value pairs." >&2
    return 2
  fi
  local -a keys=() values=() seen=()
  while [ $# -gt 0 ]; do
    env_key_ok "$1" || { echo "env_update: not a setting name: $1" >&2; return 2; }
    case "$2" in
      *$'\n'*|*$'\r'*) echo "env_update: $1 may not contain a line break." >&2; return 2 ;;
    esac
    keys+=("$1"); values+=("$2"); seen+=(0)
    shift 2
  done
  n=${#keys[@]}
  [ -f "$file" ] || { echo "env_update: $file does not exist." >&2; return 1; }
  tmp="$(mktemp "${file}.new.XXXXXX")" || return 1
  chmod 600 "$tmp"
  while IFS= read -r line || [ -n "$line" ]; do
    found=-1
    for ((i = 0; i < n; i++)); do
      if [[ "$line" == "${keys[i]}="* ]]; then found=$i; break; fi
    done
    if [ "$found" -lt 0 ]; then
      printf '%s\n' "$line" || bad=1
    elif [ "${seen[found]}" -eq 0 ]; then
      printf '%s=%s\n' "${keys[found]}" "${values[found]}" || bad=1
      seen[found]=1
    fi
  done <"$file" >"$tmp" || bad=1
  for ((i = 0; i < n; i++)); do
    [ "${seen[i]}" -eq 1 ] || printf '%s=%s\n' "${keys[i]}" "${values[i]}" >>"$tmp" || bad=1
  done
  env_write_ok "$file" "$tmp" "$bad" || return 1
  chown --reference="$file" "$tmp" 2>/dev/null || true
  chmod 600 "$tmp"
  mv -f "$tmp" "$file"
}

# set_env <file> <key> <value>: one key (kept for older callers).
set_env() {
  env_update "$1" "$2" "$3"
}

# env_loose_line <file> <key>: succeeds when the file sets the key in a form
# docker compose reads but env_get does not ("KEY = value", "export KEY=value",
# a leading space).
env_loose_line() {
  local file="$1" key="$2" line
  while IFS= read -r line || [ -n "$line" ]; do
    [[ "$line" == "${key}="* ]] && continue
    [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*= ]] && return 0
  done <"$file"
  return 1
}

# env_add_missing <file> <key> <value>: add the key only when .env has no
# line for it (start-portal.sh's new settings); never changes a set value.
env_add_missing() { env_locked env_add_missing_now "$@"; }
env_add_missing_now() {
  local file="$1" key="$2" value="$3" line
  env_key_ok "$key" || return 2
  while IFS= read -r line || [ -n "$line" ]; do
    [[ "$line" == "${key}="* ]] && return 0
  done <"$file"
  env_loose_line "$file" "$key" && return 0
  env_update_now "$file" "$key" "$value"
}

# env_ensure_secret <file> <key> [bytes]: give the key a fresh random hex
# value (openssl rand, default 32 bytes) when .env has no line for it or an
# empty one; never changes a value that is set (D93: CREDENTIALS_KEK appears
# on its own at install, no manual step). A key written as "KEY = value" or
# "export KEY=value" is refused, never replaced: docker compose uses it, and a
# new line under it would win and lock away everything sealed with it. Prints
# the key's name only, never the value.
# Looked for and added under one lock: two scripts never make two values.
env_ensure_secret() { env_locked env_ensure_secret_now "$@"; }
env_ensure_secret_now() {
  local file="$1" key="$2" bytes="${3:-32}" current value
  env_key_ok "$key" || return 2
  [[ "$bytes" =~ ^[0-9]{2,3}$ ]] || return 2
  current="$(env_get "$file" "$key" || true)"
  current="${current//[\"\']/}"
  [ -z "$current" ] || return 0
  if env_loose_line "$file" "$key"; then
    echo "${key} is set in .env with spaces or \"export\" in front of its value. Write that line as ${key}=<the same value>, with no spaces, then run this again. Nothing was changed." >&2
    return 1
  fi
  value="$(openssl rand -hex "$bytes")"
  [ "${#value}" -ge 32 ] || { echo "env_ensure_secret: could not make a value." >&2; return 1; }
  echo "Adding a new random ${key} to .env"
  env_update_now "$file" "$key" "$value"
}

# write_credentials_public_key [env file]: CREDENTIALS_PUBLIC_KEY and
# CREDENTIALS_KEK_ID in .env, made in a throwaway worker container from the
# root key it already has (D-KEYS). Uses the caller's COMPOSE array and the
# image built. Only the two lines of the expected shape are taken.
write_credentials_public_key() {
  local file="${1:-.env}" out pub kid
  echo "==> Writing the root key's public key and id for web (D-KEYS)"
  out="$("${COMPOSE[@]}" run --rm --no-deps -T worker manage credentials_public_key 2>/dev/null)" \
    || { echo "Could not make the public key from CREDENTIALS_KEK." >&2; return 1; }
  pub="$(printf '%s\n' "$out" | sed -n 's/^CREDENTIALS_PUBLIC_KEY=\([A-Za-z0-9_-]\{43\}\)$/\1/p' | head -1)"
  kid="$(printf '%s\n' "$out" | sed -n 's/^CREDENTIALS_KEK_ID=\([0-9a-f]\{16\}\)$/\1/p' | head -1)"
  if [ -z "$pub" ] || [ -z "$kid" ]; then
    echo "The public key had an unexpected shape." >&2
    return 1
  fi
  env_update "$file" CREDENTIALS_PUBLIC_KEY "$pub" CREDENTIALS_KEK_ID "$kid"
}

# env_get <file> <key>: the value of the key's first line (quotes kept).
env_get() {
  local file="$1" key="$2" line
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ "$line" == "${key}="* ]]; then printf '%s\n' "${line#*=}"; return 0; fi
  done <"$file"
  return 1
}

# env_backup <file> <label>: copy the file to <file>.before-<label> (mode 600,
# same owner) and print its name. One backup per script: a new run replaces it.
env_backup() {
  local file="$1" label="$2" backup
  [[ "$label" =~ ^[a-z0-9-]{1,40}$ ]] || { echo "env_backup: bad label" >&2; return 2; }
  backup="${file}.before-${label}"
  rm -f "$backup"
  ( umask 077; cp "$file" "$backup" )
  chmod 600 "$backup"
  chown --reference="$file" "$backup" 2>/dev/null || true
  printf '%s\n' "$backup"
}

# env_restore_keys <file> <backup> <key>...: put back only these keys as the
# backup had them (a key the backup did not have is removed). Everything else
# in the file stays as it is now.
env_restore_keys() { env_locked env_restore_keys_now "$@"; }
env_restore_keys_now() {
  local file="$1" backup="$2" line key i n found tmp bad=0
  shift 2
  local -a keys=("$@") old=() had=() written=()
  n=${#keys[@]}
  # A copy that can't be read says nothing about the keys: nothing is taken out (#524).
  { [ -f "$backup" ] && cat -- "$backup" >/dev/null 2>&1; } || return 1
  for ((i = 0; i < n; i++)); do
    env_key_ok "${keys[i]}" || { echo "env_restore_keys: bad key ${keys[i]}" >&2; return 2; }
    had+=(0); old+=(""); written+=(0)
  done
  while IFS= read -r line || [ -n "$line" ]; do
    for ((i = 0; i < n; i++)); do
      if [ "${had[i]}" -eq 0 ] && [[ "$line" == "${keys[i]}="* ]]; then
        old[i]="$line"; had[i]=1
      fi
    done
  done <"$backup"
  tmp="$(mktemp "${file}.new.XXXXXX")" || return 1
  chmod 600 "$tmp"
  while IFS= read -r line || [ -n "$line" ]; do
    found=-1
    for ((i = 0; i < n; i++)); do
      if [[ "$line" == "${keys[i]}="* ]]; then found=$i; break; fi
    done
    if [ "$found" -lt 0 ]; then
      printf '%s\n' "$line" || bad=1
    elif [ "${had[found]}" -eq 1 ] && [ "${written[found]}" -eq 0 ]; then
      printf '%s\n' "${old[found]}" || bad=1
      written[found]=1
    fi
  done <"$file" >"$tmp" || bad=1
  for ((i = 0; i < n; i++)); do
    if [ "${had[i]}" -eq 1 ] && [ "${written[i]}" -eq 0 ]; then
      printf '%s\n' "${old[i]}" >>"$tmp" || bad=1
    fi
  done
  env_write_ok "$file" "$tmp" "$bad" || return 1
  chown --reference="$file" "$tmp" 2>/dev/null || true
  chmod 600 "$tmp"
  mv -f "$tmp" "$file"
}

# env_discard_backup <backup>: remove the copy (it holds the superseded secrets).
env_discard_backup() {
  [ -n "$1" ] || return 0
  [ "$1" != "${ENV_KEPT:-}" ] || return 0  # the only copy of values that could not be put back
  shred -u "$1" 2>/dev/null || rm -f "$1"
}

# env_keep_backup <backup>: the copy holds the only values that work, so it gets a
# name no later run of the same script reuses (SIR-651). Prints that name.
env_keep_backup() {
  local kept
  kept="${1/.env.before-/.env.kept-}-$(date -u +%Y%m%d-%H%M%S)-$$"
  mv -n -- "$1" "$kept" || kept="$1"
  printf '%s\n' "$kept"
}

# env_undo <file> <backup> <what> <key>...: put the keys back and say what is true: the
# previous <what> are in the file again, or they could not be written and the copy
# stays under a name of its own (catch-up #516, SIR-703). Fails in the second case;
# the caller then leaves the copy alone.
env_undo() {
  local file="$1" backup="$2" what="$3" kept
  shift 3
  if ! { [ -f "$backup" ] && cat -- "$backup" >/dev/null 2>&1; }; then
    echo "ERROR: the copy of the previous $what is gone, so they could NOT be put back in .env: it holds the new values. Enter the right ones again." >&2
    return 1
  fi
  if env_restore_keys "$file" "$backup" "$@"; then
    echo "The previous $what are back in .env (nothing else in it was changed)." >&2
    return 0
  fi
  kept="$(env_keep_backup "$backup")"
  ENV_KEPT="$kept"  # also when it could not be renamed: the script's clean-up leaves it (#609)
  echo "ERROR: the previous $what could NOT be put back in .env. They are kept on this server, readable by root only, in $kept. Put them back by hand, then delete that file." >&2
  return 1
}

# branch_allowed <branch> <ALLOW_BRANCH from .env>: installs come from main,
# or from the one other branch named in ALLOW_BRANCH (review R2-011).
branch_allowed() {
  local branch="$1" allow="$2"
  [ "$branch" = "main" ] && return 0
  [ -n "$allow" ] && [ "$branch" = "$allow" ] && return 0
  return 1
}

# update_track <branch> <ALLOW_BRANCH from .env>: the branch the update agent
# checks and installs from (0.91.2). main, and the one branch ALLOW_BRANCH
# names, as themselves; any other branch (a preview, D198, or a pre-release
# branch checked out by hand, which GitHub may since have deleted) as main,
# so the release check goes on and Install now goes back to the newest
# release. Installs still come only from main or ALLOW_BRANCH (R2-011).
update_track() {
  if branch_allowed "$1" "$2"; then echo "$1"; else echo main; fi
}

# pick_release_tag  (stdin: tag names, one per line, e.g. `git tag --merged origin/main`)
# Prints the newest release tag v<MAJOR>.<MINOR>.<PATCH> (D90: the VM installs
# only released versions); pre-releases (v1.2.0-beta.1) and other names are
# skipped. Prints nothing and fails when there is none.
pick_release_tag() {
  local tag best="" a b c x y z
  while IFS= read -r tag; do
    [[ "$tag" =~ ^v([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})$ ]] || continue
    a=$((10#${BASH_REMATCH[1]})); b=$((10#${BASH_REMATCH[2]})); c=$((10#${BASH_REMATCH[3]}))
    if [ -n "$best" ]; then
      [[ "$best" =~ ^v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]
      x=$((10#${BASH_REMATCH[1]})); y=$((10#${BASH_REMATCH[2]})); z=$((10#${BASH_REMATCH[3]}))
      if [ "$a" -lt "$x" ] || { [ "$a" -eq "$x" ] && [ "$b" -lt "$y" ]; } \
         || { [ "$a" -eq "$x" ] && [ "$b" -eq "$y" ] && [ "$c" -le "$z" ]; }; then
        continue
      fi
    fi
    best="$tag"
  done
  [ -n "$best" ] || return 1
  printf '%s\n' "$best"
}

# tag_commit_known <tag> <commit> <file>: refuses (fails) when this machine
# has seen <tag> at another commit before: a release tag moved on GitHub is
# never installed (Aikido #31). A tag seen for the first time is remembered,
# one "<tag> <commit>" line each. A file that can't be read or written never
# blocks an install, but a remembered mismatch always does.
tag_commit_known() {
  local tag="${1:-}" commit="${2:-}" file="${3:-}" seen_tag seen_commit
  [[ "$tag" =~ ^v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$ && "$commit" =~ ^[0-9a-f]{40}$ && -n "$file" ]] || return 0
  if [ -f "$file" ]; then
    while read -r seen_tag seen_commit _; do
      if [ "$seen_tag" = "$tag" ]; then
        [ "$seen_commit" = "$commit" ] && return 0
        return 1
      fi
    done <"$file"
  fi
  (umask 077; printf '%s %s\n' "$tag" "$commit" >>"$file") 2>/dev/null || true
  return 0
}

# release_taken_back <commit> <file>: the release tag this machine saw at <commit> that is a
# tag no more (update-portal.sh removes one GitHub took back), or fails.
release_taken_back() {
  local commit="${1:-}" file="${2:-}" seen_tag seen_commit
  [ -f "$file" ] || return 1
  while read -r seen_tag seen_commit _; do
    [ "$seen_commit" = "$commit" ] || continue
    [[ "$seen_tag" =~ ^v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$ ]] || continue
    g show-ref --verify --quiet "refs/tags/$seen_tag" </dev/null && continue
    printf '%s\n' "$seen_tag"
    return 0
  done <"$file"
  return 1
}

# clobbered_tag <git fetch output>: the release tag git refused to move
# ("would clobber existing tag"), or nothing. git keeps this machine's copy
# of a tag that moved on GitHub and fails the fetch, so the move must be
# read here, before tag_commit_known could ever see it (0.118 review
# EXP-001).
clobbered_tag() {
  printf '%s\n' "${1:-}" \
    | sed -n 's/.*\[rejected\][[:space:]]*\(v[0-9]\{1,6\}\.[0-9]\{1,6\}\.[0-9]\{1,6\}\)[[:space:]].*would clobber existing tag.*/\1/p' \
    | head -n 1
}

# --- Previews of the next release (D198, 0.90.0) ------------------------------
# The coordinator publishes a preview by pushing a lightweight tag
# preview/<version>-<n> (for example preview/0.90.0-1) that points at a gated
# integration head. A test system (never DEPLOYMENT_STAGE=production) may
# install it on purpose from System status -> Use preview. Nobody types a
# branch: the agent finds the newest tag itself, and update-portal.sh
# installs a tag only when it has this shape, exists on GitHub and is on a
# claude/integ-* branch there. A preview runs on the local branch "preview",
# so going back to the release is the normal install (it switches to main).
PREVIEW_TAG_RE='^preview/([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})-([0-9]{1,4})$'
# shellcheck disable=SC2034  # read by update-portal.sh, portal-agent.sh, make-production.sh
PREVIEW_BRANCH=preview
PREVIEW_INTEGRATION_REFS='refs/remotes/origin/claude/integ-*'

# env_stage <.env file>: the server's DEPLOYMENT_STAGE for the scripts that
# decide on previews (security review E-5): the one DEPLOYMENT_STAGE= line,
# leading spaces, quotes, an inline comment and whitespace removed. Two or
# more such lines print nothing (the scripts and docker compose could read
# different ones), as does a missing file; nothing counts as production.
env_stage() {
  local file="$1" line value="" n=0
  [ -r "$file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [[ "$line" == DEPLOYMENT_STAGE=* ]] || continue
    n=$((n + 1))
    value="${line#*=}"
  done <"$file"
  [ "$n" -eq 1 ] || return 0
  value="${value%%#*}"
  value="${value//\"/}"
  value="${value//\'/}"
  value="${value//[[:space:]]/}"
  printf '%s' "$value"
}

# preview_allowed <stage from env_stage>: previews are for a POC install
# only, the test box included (a server's stage is "production" or "poc";
# core/settings/production.py refuses any other). Exactly "poc": an empty,
# unknown or ambiguous stage is refused (security review E-5).
preview_allowed() {
  [ "${1:-}" = poc ]
}

# auto_install_allowed <stage from env_stage>: installing each new release by
# itself (D-AUTOINSTALL) is for a test system only: a POC install, the test
# box included. Exactly "poc", read from the server's own .env by env_stage;
# an empty, unknown or ambiguous stage (two DEPLOYMENT_STAGE lines) is
# refused, so the production site can never install by itself whatever the
# portal's database says.
auto_install_allowed() {
  [ "${1:-}" = poc ]
}

# release_settled <made> <now> (unix seconds): the release has been out for
# at least 15 minutes (AUTO_INSTALL_QUIET_SECONDS), so releases tagged closer
# together install as one, the newest (D-AUTOINSTALL, 0.97.0 review BUG-003).
# A time that can't be read counts as not settled.
release_settled() {
  local made="${1:-}" now="${2:-}" quiet="${AUTO_INSTALL_QUIET_SECONDS:-900}"
  [[ "$made" =~ ^[0-9]{1,12}$ && "$now" =~ ^[0-9]{1,12}$ && "$quiet" =~ ^[0-9]{1,6}$ ]] || return 1
  [ $(( now - made )) -ge "$quiet" ]
}

# first_seen <commit> <now> <file>: when this machine first saw the release
# commit (unix seconds), kept in <file> as "<commit> <seconds>". A new commit
# starts its clock now. The quiet period counts from here, not from the
# commit's own time, which its author sets (0.98.0 review, info). Prints
# nothing when the commit or the time can't be read.
first_seen() {
  local commit="${1:-}" now="${2:-}" file="${3:-}" seen_commit="" seen_at=""
  [[ "$commit" =~ ^[0-9a-f]{7,40}$ && "$now" =~ ^[0-9]{1,12}$ && -n "$file" ]] || return 0
  if [ -f "$file" ]; then
    read -r seen_commit seen_at _ <"$file" || true
  fi
  if [ "$seen_commit" = "$commit" ] && [[ "$seen_at" =~ ^[0-9]{1,12}$ ]] && [ "$seen_at" -le "$now" ]; then
    printf '%s\n' "$seen_at"
    return 0
  fi
  (umask 077; printf '%s %s\n' "$commit" "$now" >"$file") 2>/dev/null || return 0
  printf '%s\n' "$now"
}

# preview_tag_ok <tag>: the shape preview/<MAJOR>.<MINOR>.<PATCH>-<n> only.
preview_tag_ok() {
  [[ "$1" =~ $PREVIEW_TAG_RE ]]
}

# sort_preview_tags  (stdin: tag names, one per line): the preview tags only,
# newest first (by version, then by its number).
sort_preview_tags() {
  local tag
  while IFS= read -r tag; do
    [[ "$tag" =~ $PREVIEW_TAG_RE ]] || continue
    printf '%05d%05d%05d%05d %s\n' "$((10#${BASH_REMATCH[1]}))" "$((10#${BASH_REMATCH[2]}))" \
      "$((10#${BASH_REMATCH[3]}))" "$((10#${BASH_REMATCH[4]}))" "$tag"
  done | LC_ALL=C sort -r -u | cut -d' ' -f2
}

# pick_preview_tag  (stdin: tag names): the newest preview tag; prints nothing
# and fails when there is none.
pick_preview_tag() {
  local best
  best="$(sort_preview_tags | head -1)"
  [ -n "$best" ] || return 1
  printf '%s\n' "$best"
}

# preview_tags_from_refs  (stdin: `git ls-remote --tags origin 'refs/tags/preview/*'`):
# the tag names, without the peeled "^{}" lines.
preview_tags_from_refs() {
  awk '{ print $2 }' | sed -n 's|^refs/tags/\(preview/[^^]*\)$|\1|p'
}

# preview_sha_from_refs <tag>  (stdin: the same listing): the commit the tag
# names on GitHub (an annotated tag's peeled commit when there is one).
preview_sha_from_refs() {
  local refs sha
  refs="$(cat)"
  sha="$(awk -v r="refs/tags/$1^{}" '$2 == r { print $1 }' <<<"$refs" | head -1)"
  [ -n "$sha" ] || sha="$(awk -v r="refs/tags/$1" '$2 == r { print $1 }' <<<"$refs" | head -1)"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || return 1
  printf '%s\n' "$sha"
}

# preview_fetch <tag>: that one tag and the integration branches from GitHub
# (integration branches deleted there are pruned here). Needs g.
preview_fetch() {
  preview_tag_ok "$1" || return 1
  g fetch --quiet --prune --no-tags origin "+refs/tags/$1:refs/tags/$1" \
    "+refs/heads/claude/integ-*:$PREVIEW_INTEGRATION_REFS"
}

# preview_verified <tag> <commit on GitHub>: the fetched tag names that commit
# and an integration branch on GitHub contains it. Needs g.
preview_verified() {
  local here
  preview_tag_ok "$1" || return 1
  [[ "$2" =~ ^[0-9a-f]{40}$ ]] || return 1
  here="$(g rev-parse --verify --quiet "refs/tags/$1^{commit}" 2>/dev/null)" || return 1
  [ "$here" = "$2" ] || return 1
  [ -n "$(g for-each-ref --contains "$2" --format='%(refname)' "$PREVIEW_INTEGRATION_REFS" 2>/dev/null)" ]
}

# tunnel_token_ok <token>: a Cloudflare tunnel token as the dashboard shows it
# (base64 text, at least 100 characters); nothing else may reach .env.
tunnel_token_ok() {
  if [ "${#1}" -lt 100 ]; then
    echo "That does not look like a tunnel token (too short)." >&2
    return 1
  fi
  if ! [[ "$1" =~ ^[A-Za-z0-9+/=_-]+$ ]]; then
    echo "That does not look like a tunnel token (unexpected characters)." >&2
    return 1
  fi
  return 0
}

# hostname_ok <name>: a plain lower-case DNS name with at least one dot.
hostname_ok() {
  [[ "$1" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$ ]]
}

# release_git <user> <dir> <git args...>: git in the checkout, as the user who
# owns it (root runs it directly; safe.directory lets root read it either way).
release_git() {
  local user="$1" dir="$2"
  shift 2
  if [ "$user" = "root" ] || [ "$(id -un)" = "$user" ]; then
    git -c safe.directory="$dir" -C "$dir" "$@"
  else
    sudo -u "$user" -H git -C "$dir" "$@"
  fi
}

# --- This server's own key for the portal's code (D-CODE-KEY) -----------------
# The code may be private, so each server signs in to GitHub with a key of its
# own: made here, never leaving the server, and added by a person to the
# repository's deploy keys, where it can only read that one repository. Until
# GitHub accepts it, updates keep coming from the public address; from the
# first time it is accepted they come from GitHub with the key, and nothing
# goes back to the public address by itself.

CODE_REPO="suspicious-goose/HOA-Portal"
CODE_SSH_URL="ssh://git@ssh.github.com:443/$CODE_REPO.git"  # port 443: open wherever https is
CODE_KEY_DIR="${HOA_CODE_KEY_DIR:-/etc/hoa-portal-code-key}"
# GitHub's own Ed25519 host key, as GitHub publishes it (SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU).
CODE_HOST_KEY="[ssh.github.com]:443 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

# code_ssh_command: how git reaches GitHub with the key. Nothing of the user's
# own ssh settings counts, and a host with another key is refused.
code_ssh_command() {
  printf 'ssh -F /dev/null -i %s/key -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile=%s/known_hosts' \
    "$CODE_KEY_DIR" "$CODE_KEY_DIR"
}

# code_host_key: the host key GitHub must show. If GitHub ever replaces it, root
# can put the new line in $CODE_KEY_DIR/host_key by hand, so the release that
# brings it here can still be fetched (docs/runbook.md).
code_host_key() {
  if [ -s "$CODE_KEY_DIR/host_key" ]; then head -n 1 "$CODE_KEY_DIR/host_key"
  else printf '%s\n' "$CODE_HOST_KEY"; fi
}

# code_key_answer <git's output>: refused (the key is not on GitHub), mismatch
# (the other side did not prove to be GitHub) or unreachable (anything else).
code_key_answer() {
  # ssh's and GitHub's own words only: git says "Permission denied" about a file here too.
  if grep -qiE 'host key verification failed|no matching host key type' <<<"$1"; then echo mismatch
  elif grep -qiE 'permission denied \(publickey|^error: repository not found' <<<"$1"; then echo refused
  else echo unreachable; fi
}

# code_key_ensure <owner> [<key file to take over>]: the key, readable only by
# the user who owns the checkout (git runs as them). An existing key is kept.
# Runs with every update check, so nothing is written unless it changes: the
# nightly check of the system's files would report it (harden-host.sh, AIDE).
code_key_ensure() {
  local owner="$1" given="${2:-}" work
  # Open to read, also one made or closed by something else: git runs as <owner>, and the key
  # itself is theirs alone.
  if [ "$(stat -c %a "$CODE_KEY_DIR" 2>/dev/null)" != 755 ]; then
    install -d -m 0755 "$CODE_KEY_DIR" || return 1
  fi
  if [ -n "$given" ]; then
    # Ed25519 like the ones made here: the Portal update card shows no other kind (code_key_public).
    case "$(ssh-keygen -y -P '' -f "$given" 2>/dev/null)" in
      "ssh-ed25519 "*) ;;
      *) echo "$given is not an Ed25519 private key without a passphrase." >&2; return 1 ;;
    esac
    if cmp -s "$given" "$CODE_KEY_DIR/key"; then given=""; fi
  fi
  if [ -n "$given" ] || [ ! -s "$CODE_KEY_DIR/key" ]; then
    command -v ssh-keygen >/dev/null 2>&1 || { echo "ssh-keygen is not installed." >&2; return 1; }
    work="$(mktemp -d "$CODE_KEY_DIR/.new.XXXXXX")" || return 1
    if [ -n "$given" ]; then
      # A copy cut off (a full disk) never takes the place of the key in use.
      ( umask 077; cat "$given" >"$work/key" ) || { rm -rf "$work"; return 1; }
    else
      ssh-keygen -q -t ed25519 -N '' -C "hoa-portal" -f "$work/key" </dev/null || { rm -rf "$work"; return 1; }
    fi
    chmod 400 "$work/key"
    mv -f "$work/key" "$CODE_KEY_DIR/key" || { rm -rf "$work"; return 1; }
    rm -rf "$work" "$CODE_KEY_DIR/key.pub"
  fi
  # Root may read it whoever owns it; ssh refuses a key others can read.
  if [ "$(stat -c %U "$CODE_KEY_DIR/key")" != "$owner" ]; then chown "$owner" "$CODE_KEY_DIR/key" || return 1; fi
  if [ ! -s "$CODE_KEY_DIR/key.pub" ]; then
    if ! ssh-keygen -y -P '' -f "$CODE_KEY_DIR/key" >"$CODE_KEY_DIR/key.pub.new" 2>/dev/null; then
      rm -f "$CODE_KEY_DIR/key.pub.new"
      return 1
    fi
    mv -f "$CODE_KEY_DIR/key.pub.new" "$CODE_KEY_DIR/key.pub"
    chmod 644 "$CODE_KEY_DIR/key.pub"
  fi
  if [ "$(cat "$CODE_KEY_DIR/known_hosts" 2>/dev/null)" != "$(code_host_key)" ]; then
    code_host_key >"$CODE_KEY_DIR/known_hosts.new" && chmod 644 "$CODE_KEY_DIR/known_hosts.new" \
      && mv -f "$CODE_KEY_DIR/known_hosts.new" "$CODE_KEY_DIR/known_hosts" || return 1
  fi
}

# code_key_is_ours <file>: is this the key in use itself, also through a link?
code_key_is_ours() {
  [ "$1" -ef "$CODE_KEY_DIR/key" ]
}

# code_key_public: the public half as one line (type and key), to add on GitHub.
code_key_public() {
  awk 'NR == 1 && $1 == "ssh-ed25519" && $2 ~ /^[A-Za-z0-9+\/=]+$/ { print $1, $2 }' "$CODE_KEY_DIR/key.pub" 2>/dev/null
}

# code_key_try <owner> <dir>: does GitHub let this key read the code? Prints
# ok, or what code_key_answer makes of git's words.
code_key_try() {
  local out
  if out="$(release_git "$1" "$2" -c core.sshCommand="$(code_ssh_command)" \
        ls-remote "$CODE_SSH_URL" refs/heads/main 2>&1 </dev/null)" \
      && grep -qE '^[0-9a-f]{40}[[:space:]]refs/heads/main$' <<<"$out"; then
    echo ok
  else
    code_key_answer "$out"
  fi
}

# code_key_works <owner> <key file>: code_key_try with another key, from a folder of its
# own, so the key in use stays as it is. Needs no checkout.
code_key_works() (
  host_key="$(code_host_key)"
  CODE_KEY_DIR="$(mktemp -d)" || { echo unreachable; exit 0; }
  trap 'rm -rf "$CODE_KEY_DIR"' EXIT
  chmod 755 "$CODE_KEY_DIR"
  printf '%s\n' "$host_key" >"$CODE_KEY_DIR/host_key"
  if code_key_ensure "$1" "$2"; then code_key_try "$1" /; else echo no-key; fi
)

# code_source_ours <owner> <dir>: does this checkout fetch from one of the portal's own
# addresses, not one set by hand?
code_source_ours() {
  case "$(release_git "$1" "$2" remote get-url origin 2>/dev/null || true)" in
    "$CODE_SSH_URL"|https://updates.oakcreekhoa.com/HOA-Portal|https://updates.oakcreekhoa.com/HOA-Portal.git) ;;
    "https://github.com/$CODE_REPO"|"https://github.com/$CODE_REPO.git") ;;
    *) return 1 ;;
  esac
}

# code_source_refresh <owner> <dir>: make the key when there is none, try it
# and use it once GitHub accepts it. Sets CODE_KEY_STATE:
#   ok       updates come from GitHub with this server's key
#   waiting  the key is not on GitHub yet; updates use the public address
#   refused  the key was in use and GitHub refuses it now
#   mismatch the other side did not prove to be GitHub; the key is not used there
#   unreachable, no-key (could not be made), other (an address set by hand: left alone)
# shellcheck disable=SC2034  # read by portal-agent.sh
code_source_refresh() {
  local owner="$1" dir="$2" answer
  code_source_ours "$owner" "$dir" || { CODE_KEY_STATE=other; return 0; }
  code_key_ensure "$owner" || { CODE_KEY_STATE=no-key; return 0; }
  answer="$(code_key_try "$owner" "$dir")"
  if [ "$answer" = ok ]; then
    if release_git "$owner" "$dir" config core.sshCommand "$(code_ssh_command)" \
       && release_git "$owner" "$dir" remote set-url origin "$CODE_SSH_URL"; then
      CODE_KEY_STATE=ok
    else
      CODE_KEY_STATE=no-key
    fi
  elif [ "$answer" = refused ] && [ "$(release_git "$owner" "$dir" remote get-url origin)" != "$CODE_SSH_URL" ]; then
    CODE_KEY_STATE=waiting
  else
    CODE_KEY_STATE="$answer"
  fi
}

# checkout_release <dir> <user>: put the checkout's main branch at the newest
# release tag on origin/main (D90, the same pick_release_tag as
# update-portal.sh and the agent). The one code path for the first checkout
# (install.sh, provision-vm.sh, D94): a fresh `git clone --no-checkout` is
# checked out at the tag; an existing checkout only ever moves forward to it,
# never over local edits and never with a reset (updates are update-portal.sh's
# job). Prints the tag it is at.
checkout_release() {
  local dir="$1" user="$2" tag
  release_git "$user" "$dir" fetch --quiet --tags origin main \
    || { echo "Could not fetch the portal code from GitHub (check the server's internet access)." >&2; return 1; }
  tag="$(release_git "$user" "$dir" tag --merged origin/main --list 'v*' | pick_release_tag)" \
    || { echo "GitHub has no release of the portal yet (no v<MAJOR>.<MINOR>.<PATCH> tag on main)." >&2; return 1; }
  if [ ! -f "$dir/.git/index" ]; then
    # A fresh clone with nothing checked out yet.
    release_git "$user" "$dir" checkout --quiet -B main "$tag" \
      || { echo "The portal code of $tag could not be put in $dir." >&2; return 1; }
    release_git "$user" "$dir" branch --quiet --set-upstream-to=origin/main main
  elif [ "$(release_git "$user" "$dir" rev-parse HEAD)" = "$(release_git "$user" "$dir" rev-parse "$tag^{commit}")" ]; then
    :
  elif [ "$(release_git "$user" "$dir" rev-parse --abbrev-ref HEAD)" = "main" ] \
       && [ -z "$(release_git "$user" "$dir" status --porcelain --untracked-files=no)" ] \
       && release_git "$user" "$dir" merge-base --is-ancestor HEAD "$tag"; then
    release_git "$user" "$dir" merge --ff-only --quiet "$tag" \
      || { echo "$dir could not be moved to $tag (a file of its own may be in the way)." >&2; return 1; }
  else
    echo "The checkout in $dir is not an older release on main; left as it is (update with update-portal.sh)." >&2
    release_git "$user" "$dir" describe --tags --always 2>/dev/null || true
    return 0
  fi
  printf '%s\n' "$tag"
}

# --- What the portal is actually running (task #91, 0.65.0) ------------------
# An update that stopped after moving the checkout but before the rebuild left
# the code at the new release while web still served the old one, and the
# next run said "Already at ... Nothing to do" (the agent then recorded
# "Update installed"). These helpers ask the running web container instead of
# the checkout. They need COMPOSE (the docker compose command array) and g
# (git in the checkout as its owner), both set by the scripts that source this.

# Paths an update may change without a restart: documentation and the
# regression suite (update-portal.sh's "only documentation changed").
DOCS_ONLY_RE='^(docs/|regression/|[^/]*\.md$|[^/]+/[^/]*\.md$)'

# running_commit: the commit the running web container was started from
# (start-portal.sh exports APP_VERSION=<short commit> into it), hex only.
# Empty when web is not running or does not say.
running_commit() {
  ( "${COMPOSE[@]}" exec -T web printenv APP_VERSION 2>/dev/null || true ) \
    | head -1 | LC_ALL=C tr -cd '0-9a-f' | cut -c1-40
}

# keep_running_version: for a script that only recreates web and worker. Compose
# gives them APP_VERSION from its own environment: the version they already say,
# as their image does not change. A web that doesn't answer (Docker was just restarted)
# is asked through its container's own settings (#592). The checkout may be ahead of the
# image: nothing is claimed when neither says, nor for "dev", which is no commit.
keep_running_version() {
  local now box
  now="$(running_commit)"
  if [ "${#now}" -lt 7 ]; then
    box="$( ("${COMPOSE[@]}" ps -aq web 2>/dev/null || true) | head -1)"
    now="$( (docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${box:-none}" \
      2>/dev/null || true) | sed -n 's/^APP_VERSION=//p' | head -1 | LC_ALL=C grep -xE '[0-9a-f]{7,40}' || true)"
  fi
  [ "${#now}" -lt 7 ] || export APP_VERSION="$now"
}

# running_is_current <revision>: succeeds when the running web container
# serves <revision>, or an older commit that differs from it only in
# documentation. Fails when web does not answer or names a commit this
# checkout does not know.
running_is_current() {
  local running full want
  running="$(running_commit)"
  [ "${#running}" -ge 7 ] || return 1
  full="$(g rev-parse --verify --quiet "$running^{commit}" 2>/dev/null)" || return 1
  want="$(g rev-parse --verify --quiet "$1^{commit}" 2>/dev/null)" || return 1
  [ "$full" = "$want" ] && return 0
  g merge-base --is-ancestor "$full" "$want" 2>/dev/null || return 1
  docs_only_between "$full" "$want"
}

# docs_only_between <from> <to>: succeeds when every file that differs
# between the two commits is documentation or the regression suite
# (DOCS_ONLY_RE). 0.80.0 (the owner's 4-second "Not installed"): this was
# `! git diff --name-only | grep -qvE`, and under `set -o pipefail` grep -q
# stopping at the first code file let git die of SIGPIPE while it still wrote
# a long list; the failed pipeline, inverted by `!`, read as "documentation
# only", so the update skipped its rebuild. A git that fails also read as
# "documentation only". Now the list is read whole first and a failing git
# means "not documentation only" (rebuild).
docs_only_between() {
  local names
  # --no-renames: a code file moved into docs/ lists its old path too (R-4).
  names="$(g diff --no-renames --name-only "$1" "$2" 2>/dev/null)" || return 1
  [ -n "$names" ] || return 0
  # The manuals the help assistant quotes are in the image (D-ASSISTANT-MANUALS).
  grep -qE '^docs/manual/(board|finance|arc|manager)\.md$' <<<"$names" && return 1
  ! grep -qvE "$DOCS_ONLY_RE" <<<"$names"
}

# running_label: the running version as people know it, "v0.63.0 (abc1234)"
# for a release, "commit abc1234" otherwise, or "a version it could not read".
running_label() {
  local running tag
  running="$(running_commit)"
  [ "${#running}" -ge 7 ] || { echo "a version it could not read"; return 0; }
  if tag="$(g describe --tags --exact-match --match 'v*' "$running" 2>/dev/null)"; then
    echo "$tag (${running:0:12})"
  elif tag="$(g describe --tags --exact-match --match 'preview/*' "$running" 2>/dev/null)" \
       && [[ "$tag" =~ $PREVIEW_TAG_RE ]]; then
    echo "a preview of ${BASH_REMATCH[1]}.${BASH_REMATCH[2]}.${BASH_REMATCH[3]} (${running:0:12})"
  else
    echo "commit ${running:0:12}"
  fi
}

# update_reason_message <exit code> <reason> <running label> <wanted label>:
# the plain words System status shows for an update that did not install
# (0.80.0). update-portal.sh ends each outcome with one "REASON: <word>"
# line and a distinct exit code; a reason counts only with its own code, so
# a command that happens to fail with the same number reads as the general
# message. No script, path or command is named (D117): "the last update log"
# is Server tasks -> Show the last update log.
update_reason_message() {
  local rc="$1" reason="$2" running="$3" want="$4"
  local see="Server tasks -> Show the last update log has the details."
  case "$rc:$reason" in
    0:already-current|0:docs-only|0:installed|0:)
      echo "Not installed: after the update the portal is still running $running, not $want. The update found nothing to rebuild, which should not happen. Install it again; if this repeats, whoever manages the server should look at the update log. $see" ;;
    3:not-running-new)
      echo "Not installed: after the update the portal is still running $running, not $want. The new version was built and started but did not answer in time. Install it again; if this repeats, whoever manages the server should look at the update log. $see" ;;
    4:newer-than-release)
      echo "Not installed: the server already runs $running, a test version newer than this release that was put there on purpose. It moves on with the next release." ;;
    4:unfinished-newer)
      echo "Not installed: a version newer than this release was put on the server on purpose, but that update did not finish, so the portal runs $running or not every part of it is running. Whoever manages the server should finish it. $see" ;;
    5:github-unreachable)
      echo "Not installed: the server could not reach GitHub to fetch the release. Check the server's internet connection, then install it again." ;;
    19:key-refused)
      echo "Not installed: GitHub no longer accepts this server's key. A sysadmin adds it on GitHub again: System administration, Updates shows the key and the steps. Then install it again." ;;
    19:github-identity)
      echo "Not installed: the server that answered could not prove that it is GitHub, so nothing was fetched. Whoever manages the server should look at it before the next update. $see" ;;
    6:local-edits)
      echo "Not installed: the portal's code on the server has local changes, and an update never overwrites them. Whoever manages the server should look at them. $see" ;;
    7:diverged)
      echo "Not installed: the portal's code on the server has changes this release does not have, and an update never overwrites them. Whoever manages the server should look at them. $see" ;;
    8:no-release)
      echo "Not installed: there is no release to install yet." ;;
    10:preview-refused)
      echo "Not installed: previews are never installed on the production site." ;;
    11:preview-missing)
      echo "Not installed: that preview is no longer on GitHub. Check again for the newest preview." ;;
    12:preview-not-integration)
      echo "Not installed: that preview is not on an integration branch on GitHub, so it is not installed." ;;
    13:tag-moved)
      echo "Not installed: the release's tag on GitHub now points at different code than when this server first saw it, so it is not installed. Whoever manages the repository should check who moved it. $see" ;;
    14:service-down)
      echo "Not finished: the portal is now running $running, but one of its required services (the web site, the background worker or the database) did not start, so email and scheduled work may be stopped. Use Restart the portal on Server tasks; if this repeats, whoever manages the server should look at the update log. $see" ;;
    17:half-restored)
      echo "Not installed: a restore from a backup did not finish, so the portal stays stopped until whoever manages the server puts it back. $see" ;;
    18:backup-failed)
      echo "Not installed: this release changes the database, so the server takes a backup first, and that backup failed. Nothing was changed. Check Backups on System administration (disk space is the usual cause), then install it again. $see" ;;
    16:update-running)
      echo "Waiting: another update of the portal was still running on the server. This one starts by itself once that is done." ;;
    15:release-gone)
      echo "Not installed: the release that was checked is no longer on GitHub. Check again for the newest release." ;;
    9:folder-name)
      echo "Not installed: the portal's folder on the server has a name its settings can't hold. Whoever manages the server should rename the folder; the update log says how. $see" ;;
    9:checkout-broken)
      echo "Not installed: the portal's code on the server is not on a branch, so the update cannot tell what to install. Whoever manages the server should look at it. $see" ;;
    *)
      echo "Not installed: the update stopped before it finished. $see" ;;
  esac
}

# wait_running_current <revision> <seconds>: poll every UPDATE_POLL_SECONDS
# (default 5) until running_is_current <revision>, for at most <seconds>.
wait_running_current() {
  local deadline=$((SECONDS + $2))
  while :; do
    running_is_current "$1" && return 0
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep "${UPDATE_POLL_SECONDS:-5}"
  done
}

# --- Progress lines for long waits (b083) -------------------------------------
# A first install has quiet stretches (the database set-up, ClamAV's first
# signature download, the image build) that looked like a hang. phase_run says
# what it is doing, prints a heartbeat every HEARTBEAT_SECONDS (default 30) and
# the time taken. It only reports: it never times anything out (a slow first
# install must finish), and returns the command's own exit status. Lines carry
# no secrets, addresses or personal data.

# format_elapsed <seconds>: "42 s", "2 min" or "2 min 5 s".
format_elapsed() {
  local s="$1"
  if [ "$s" -lt 60 ]; then echo "$s s"
  elif [ $((s % 60)) -eq 0 ]; then echo "$((s / 60)) min"
  else echo "$((s / 60)) min $((s % 60)) s"; fi
}

# pending_services_words: plain words for the containers that are not ready
# yet (needs COMPOSE), comma separated. Empty when none or unknown.
pending_services_words() {
  local out svc state health code words="" w
  out="$("${COMPOSE[@]}" ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}' </dev/null 2>/dev/null)" || return 0
  while IFS='|' read -r svc state health code; do
    [ -n "$svc" ] || continue
    case "$svc" in
      migrate|create-bucket|keys-rewrap)
        [ "$state" = "exited" ] && [ "$code" = "0" ] && continue ;;
      *)
        [ "$state" = "running" ] && { [ -z "$health" ] || [ "$health" = "healthy" ]; } && continue ;;
    esac
    case "$svc" in
      postgres) w="the database server" ;;
      migrate) w="the database set-up" ;;
      create-bucket) w="the file store" ;;
      keys-rewrap) w="the key check" ;;
      web) w="the web site" ;;
      worker) w="the background worker" ;;
      clamav) w="the virus scanner (ClamAV)" ;;
      cloudflared) w="the secure tunnel" ;;
      *) w="a background service" ;;
    esac
    words="${words:+$words, }$w"
  done <<<"$out"
  printf '%s' "$words"
}

# services_not_ready <service>...: the named services that are not running (or
# not healthy, where they have a health check), space separated (needs
# COMPOSE). Every one of them when docker compose cannot say. A one-off container (an off-site
# step's, named <project>-worker-run-<id>) never stands in for the service.
services_not_ready() {
  local out want svc state health name found missing=""
  out="$("${COMPOSE[@]}" ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.Name}}' </dev/null 2>/dev/null)" || out=""
  for want in "$@"; do
    found=0
    while IFS='|' read -r svc state health name; do
      [[ "$name" != *-"$want"-run-* ]] || continue
      if [ "$svc" = "$want" ] && [ "$state" = "running" ] \
         && { [ -z "$health" ] || [ "$health" = "healthy" ]; }; then found=1; fi
    done <<<"$out"
    [ "$found" -eq 1 ] || missing="${missing:+$missing }$want"
  done
  printf '%s' "$missing"
}

# wait_services_ready <seconds> <service>...: poll until services_not_ready
# names none of them, for at most <seconds>.
wait_services_ready() {
  local deadline=$((SECONDS + $1))
  shift
  while [ -n "$(services_not_ready "$@")" ]; do
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep "${SERVICE_POLL_SECONDS:-5}"
  done
}

# database_setup_running: whether the one-shot migrate container is still at work.
database_setup_running() {
  [ -n "$("${COMPOSE[@]}" ps -q --status running migrate </dev/null 2>/dev/null)" ]
}

# wait_database_setup <seconds>: until it is done, for at most <seconds>.
wait_database_setup() {
  local deadline=$((SECONDS + $1))
  while database_setup_running; do
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep "${SERVICE_POLL_SECONDS:-5}"
  done
}

# left_unstarted (#728): web's container id when an update or start was cut off (a power
# failure) after its containers were made and before they were started: Docker restarts what
# was running, never these. Not one a person stopped ("exited"), nor while the database set-up
# or a script that starts the portal runs, nor in a half-restored database. Three tries per
# container, ten minutes apart.
LEFT_UNSTARTED_FILE="${LEFT_UNSTARTED_FILE:-/var/lib/hoa-portal/left-unstarted}"
left_unstarted() {
  local id made tried=0 last="" now
  ! half_restored && ! database_setup_running || return 1
  id="$("${COMPOSE[@]}" ps -aq --status created web </dev/null 2>/dev/null | head -1 | tr -cd '0-9a-f')" || id=""
  [ -n "$id" ] || return 1
  ! pgrep -f '(start|update|restart|restore)-portal\.sh|infra/poc/(install|make-production|reseed-demo|server-secrets|refresh-test-copy)\.sh' >/dev/null || return 1
  now="$(date +%s)"
  made="$(date -d "$(docker inspect -f '{{.Created}}' "$id" 2>/dev/null)" +%s 2>/dev/null)" || return 1
  [ $((now - made)) -ge 600 ] || return 1
  if [ -f "$LEFT_UNSTARTED_FILE" ]; then
    read -r last tried made <"$LEFT_UNSTARTED_FILE" || true
    [ "$last" = "$id" ] || tried=0
    if [ "$tried" -gt 0 ]; then [ "$tried" -lt 3 ] && [ $((now - made)) -ge 600 ] || return 1; fi
  fi
  printf '%s %s %s\n' "$id" $((tried + 1)) "$now" >"$LEFT_UNSTARTED_FILE" || return 1
  printf '%s' "$id"
}

# worker_restarts: how often Docker restarted the worker's container.
worker_restarts() {
  local id
  id="$("${COMPOSE[@]}" ps -q worker </dev/null 2>/dev/null | head -1 | tr -cd '0-9a-f')" || id=""
  [ -z "$id" ] || docker inspect -f '{{.RestartCount}}' "$id" 2>/dev/null | tr -cd '0-9' || true
}

# worker_stays_up: the worker has no health check and restarts by itself, so
# one that crashes at once looks "running" now and then: it has to be running
# WORKER_SETTLE_SECONDS (default 15) later too, without a restart in between.
worker_stays_up() {
  local before
  before="$(worker_restarts)"
  sleep "${WORKER_SETTLE_SECONDS:-15}"
  [ -z "$(services_not_ready worker)" ] && [ "$(worker_restarts)" = "$before" ]
}

# portal_services_down: what keeps the portal from being "running", in words;
# empty when the web site, the database and the worker all stay up. The one
# check wherever an update is called installed or a failure cleared.
portal_services_down() {
  local down
  down="$(services_not_ready postgres web worker)"
  if [ -z "$down" ] && ! worker_stays_up; then down="worker (it keeps restarting)"; fi
  printf '%s' "$down"
}

# backup_can_run: true when the database a backup reads from is running; backup.sh
# starts a container of its own when web or the worker is stopped. web_is_down: then an
# update may be the repair. Only for the backup before an update, never for calling an
# update installed (portal_services_down).
backup_can_run() { [ -z "$(services_not_ready postgres)" ]; }
web_is_down() { [ -n "$(services_not_ready web)" ]; }

# heartbeat_line <short name> <seconds so far> [detail function]
heartbeat_line() {
  local pending=""
  [ -z "${3:-}" ] || pending="$("$3" 2>/dev/null || true)"
  echo "Still working: $1 ($(format_elapsed "$2") so far)${pending:+; still waiting for $pending}"
}

# phase_run <short name> <start line> <detail function or ""> <command...>
# Prints <start line>, runs the command, prints a heartbeat every
# HEARTBEAT_SECONDS and, at the end, "Finished: <short name> (took ...)" or
# "Stopped: <short name> (after ...)". Returns the command's exit status.
# Ctrl-C or a stop signal stops the command too (it runs in the background,
# where a script's Ctrl-C would not reach it) and exits non-zero (release
# review R-7), so a re-run never overlaps it.
phase_run() {
  local name="$1" start="$2" detail="$3" began="$SECONDS" next pid rc old_int old_term
  shift 3
  next=$((SECONDS + ${HEARTBEAT_SECONDS:-30}))
  echo "$start"
  old_int="$(trap -p INT)"
  old_term="$(trap -p TERM)"
  "$@" &
  pid=$!
  # shellcheck disable=SC2064  # name and pid are fixed now, on purpose
  trap "phase_interrupted '$pid' 130" INT
  # shellcheck disable=SC2064
  trap "phase_interrupted '$pid' 143" TERM
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$SECONDS" -ge "$next" ]; then
      heartbeat_line "$name" $((SECONDS - began)) "$detail"
      next=$((SECONDS + ${HEARTBEAT_SECONDS:-30}))
    fi
    sleep "${HEARTBEAT_TICK:-1}"
  done
  rc=0
  wait "$pid" || rc=$?
  if [ -n "$old_int" ]; then eval "$old_int"; else trap - INT; fi
  if [ -n "$old_term" ]; then eval "$old_term"; else trap - TERM; fi
  if [ "$rc" -eq 0 ]; then echo "Finished: $name (took $(format_elapsed $((SECONDS - began))))"
  else echo "Stopped: $name (after $(format_elapsed $((SECONDS - began))); see the messages above)"; fi
  return "$rc"
}

# phase_interrupted <pid> <exit status>: phase_run's Ctrl-C and stop-signal
# handler. Stops the command it started, waits for it and exits non-zero.
phase_interrupted() {
  trap - INT TERM
  kill -TERM "$1" 2>/dev/null || true
  wait "$1" 2>/dev/null || true
  echo "Stopped: interrupted, so the step that was running was stopped too."
  exit "$2"
}

# offsite_pick <now stamp>  (stdin: backup names, oldest first, as pull_backup --list)
# Prints the newest well-formed name not dated after <now>. Names in the
# future or not shaped like a stamp are skipped with a warning, so one
# mislabelled set in the bucket cannot block every drill (R2-005); the
# chosen backup's signed stamp is still checked against its name.
offsite_pick() {
  local now="$1" name best=""
  while IFS= read -r name; do
    name="$(printf '%s' "$name" | tr -cd '0-9TZ-')"
    [ -n "$name" ] || continue
    if ! [[ "$name" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z$ ]]; then
      echo "WARNING: skipping off-site backup with an unexpected name: $name" >&2
      continue
    fi
    if [[ "$name" > "$now" ]]; then
      echo "WARNING: skipping off-site backup $name: it is dated in the future." >&2
      continue
    fi
    if [ -z "$best" ] || [[ "$name" > "$best" ]]; then best="$name"; fi
  done
  [ -n "$best" ] || return 1
  printf '%s\n' "$best"
}

# offsite_stamp_ok <stamp in the object names> <stamp inside the signed checksum> <now stamp>
# The off-site drill picks a backup by its object names; the keyed checksum
# says when it was really made. They must be the same, and not in the future,
# or an older signed backup copied under a newer name would pass (R2-002).
offsite_stamp_ok() {
  local remote="$1" signed="$2" now="$3"
  if [ -z "$signed" ] || [ "$signed" != "$remote" ]; then
    echo "The off-site backup is named $remote but its keyed checksum says ${signed:-nothing}." >&2
    return 1
  fi
  if [[ "$remote" > "$now" ]]; then
    echo "The off-site backup $remote is dated in the future." >&2
    return 1
  fi
  return 0
}

# demo_dataset_ok <name>: a demo dataset name is lower-case letters and _
# only, 1-40 characters (D53); nothing else reaches a command line.
demo_dataset_ok() {
  [[ "$1" =~ ^[a-z_]{1,40}$ ]]
}

# reseed_allowed <DEPLOYMENT_STAGE from .env> <SEED_DEMO_ALLOWED from .env>:
# a demo reseed runs only on the POC with demo data switched on (D53).
reseed_allowed() {
  local stage="$1" flag="${2,,}"
  if [ "$stage" != "poc" ] || [ "$flag" != "true" ]; then
    echo "Refusing: a demo reseed needs DEPLOYMENT_STAGE=poc and SEED_DEMO_ALLOWED=true in .env." >&2
    return 1
  fi
  return 0
}

# save_private <file> <command...>: the command's output into <file>, readable
# by its owner only (mode 600) from the first byte (a reseed's kept logins and
# configuration, D53, D-RESEED). Fails if the command fails or writes nothing.
save_private() {
  local out="$1"
  shift
  ( umask 077; "$@" >"$out" )
  chmod 600 "$out"
  [ -s "$out" ]
}

# shred_private <file...>: overwrite and remove each file that exists; never fails.
shred_private() {
  local f
  for f in "$@"; do
    if [ -f "$f" ]; then shred -u "$f" 2>/dev/null || rm -f "$f"; fi
  done
  return 0
}

# --- Restore from a backup (D98) -----------------------------------------------

# backup_stamp_ok <stamp>: backup.sh's folder name (YYYY-MM-DDTHHMMZ), nothing else.
backup_stamp_ok() {
  [[ "$1" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z$ ]]
}

# backup_release_ok <backup's APP_VERSION label> <installed VERSION>: a
# backup may be restored onto the release that made it or a newer one (the
# migrations then bring it up); one from a newer release, or one that does
# not say, is refused with a clear message. Plain comparisons, no eval.
backup_release_ok() {
  local label="$1" installed="$2" a b c x y z
  if ! [[ "$label" =~ ^([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})(-[a-z0-9]{1,40})?$ ]]; then
    echo "Refusing: the backup does not say which release made it (APP_VERSION), so it cannot be checked against this one." >&2
    return 1
  fi
  a=$((10#${BASH_REMATCH[1]})); b=$((10#${BASH_REMATCH[2]})); c=$((10#${BASH_REMATCH[3]}))
  if ! [[ "$installed" =~ ^([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})$ ]]; then
    echo "Refusing: the installed release (VERSION) is not readable." >&2
    return 1
  fi
  x=$((10#${BASH_REMATCH[1]})); y=$((10#${BASH_REMATCH[2]})); z=$((10#${BASH_REMATCH[3]}))
  if [ "$a" -gt "$x" ] || { [ "$a" -eq "$x" ] && [ "$b" -gt "$y" ]; } \
     || { [ "$a" -eq "$x" ] && [ "$b" -eq "$y" ] && [ "$c" -gt "$z" ]; }; then
    echo "Refusing: the backup was made by release $a.$b.$c, newer than the installed $x.$y.$z. Install release $a.$b.$c (or newer) first, then restore." >&2
    return 1
  fi
  return 0
}

# --- Compose files always together (D91) -------------------------------------
# On the VM the portal is the base file plus the tunnel overlay. Plain
# `docker compose ...` in the checkout reads COMPOSE_FILE from .env, so it
# uses both files too; without it, `docker compose up -d --force-recreate web`
# recreated web without the edge network and cloudflared lost the site.
PORTAL_COMPOSE_FILE="docker-compose.yml:docker-compose.tunnel.yml"

# ensure_compose_file <env file>: add COMPOSE_FILE=<both files> when the file
# has no COMPOSE_FILE line (appended; no other line is touched). A line with
# another value is replaced with env_update_now, which rewrites only that key.
# env_locked runs it without the caller's stop on errors, so a failed write says so.
ensure_compose_file() { env_locked ensure_compose_file_now "$@"; }
ensure_compose_file_now() {
  local file="$1" line current="" found=0
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ "$line" == COMPOSE_FILE=* ]]; then found=1; current="${line#COMPOSE_FILE=}"; fi
  done <"$file"
  if [ "$found" -eq 0 ]; then
    echo "Adding COMPOSE_FILE=$PORTAL_COMPOSE_FILE to .env (plain docker compose uses both files)"
    # Keep the last line intact when the file does not end with a newline.
    if [ -s "$file" ] && [ -n "$(tail -c 1 "$file")" ]; then
      printf '\n' >>"$file" || return 1
    fi
    printf 'COMPOSE_FILE=%s\n' "$PORTAL_COMPOSE_FILE" >>"$file" || return 1
  elif [ "$current" != "$PORTAL_COMPOSE_FILE" ]; then
    echo "Setting COMPOSE_FILE=$PORTAL_COMPOSE_FILE in .env (was ${current:-empty})"
    env_update_now "$file" COMPOSE_FILE "$PORTAL_COMPOSE_FILE" || return 1
  fi
  return 0
}

# ensure_app_dir <env file> <folder>: the emergency sheet prints the folder the portal is
# in, so one that isn't the installer's own is written to .env (HOST_APP_DIR). Refuses a
# name .env can't hold: the sheet would send its reader to another folder (#553).
ensure_app_dir() {
  local file="$1" folder="$2" current value
  # The real folder, so a script started through a link doesn't write another name for it.
  folder="$(readlink -m "$folder")"
  current="$(env_get "$file" HOST_APP_DIR || true)"
  # Compose reads "$name" in an unquoted value as a setting of its own (#535).
  value="$folder"
  if [[ "$folder" == *[\$\#]* ]]; then
    value="'$folder'"
    # An apostrophe ends the quotes early, and a last backslash takes the closing one with
    # it (#547): .env stays readable.
    if [[ "$folder" == *\'* || "$folder" == *\\ ]]; then
      echo "The portal's folder, $folder, has a name .env can't hold: a \$ or # in it together with an apostrophe or a backslash at its end." >&2
      echo "Nothing was changed. Rename the folder without the \$ or #, then run this again from there." >&2
      return 9
    fi
  fi
  if [ "$current" = "$value" ]; then return 0; fi
  if [ "$value" = "$folder" ] && [ "$(readlink -m "${current:-/opt/hoa-portal}")" = "$folder" ]; then return 0; fi
  echo "Setting HOST_APP_DIR=$folder in .env (the emergency sheet names it)"
  set_env "$file" HOST_APP_DIR "$value"
}

# network_names  (stdin: names, one per line): prints only plain names
# (letters, digits, _ . -), so nothing else reaches a command line or SQL.
network_names() {
  local name
  while IFS= read -r name || [ -n "$name" ]; do
    if [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$ ]]; then printf '%s\n' "$name"; fi
  done
  return 0
}

# cloudflared_networks: the running cloudflared container's id on the first
# line, its project's edge network on the second, then every network it is
# attached to. Prints nothing when cloudflared is not running. Needs COMPOSE.
cloudflared_networks() {
  local id project
  id="$("${COMPOSE[@]}" ps -q cloudflared 2>/dev/null | head -1 | tr -cd '0-9a-f')" || true
  [ -n "$id" ] || return 0
  project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$id" \
    2>/dev/null | head -1 | network_names)" || true
  printf '%s\n%s\n' "$id" "${project:-oak-creek-portal}_edge"
  docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}' \
    "$id" 2>/dev/null | network_names || true
}

# cloudflared_extra_networks: the networks cloudflared is on besides edge,
# one per line. Security review E3/E9: cloudflared belongs on edge only and
# must never reach Postgres or the file store. Needs COMPOSE.
cloudflared_extra_networks() {
  cloudflared_networks | extra_networks
}

# extra_networks  (stdin: cloudflared_networks' output): the attached
# networks other than the edge network (line 2), one per line.
extra_networks() {
  local lines edge
  lines="$(cat)"
  [ -n "$lines" ] || return 0
  edge="$(sed -n 2p <<<"$lines")"
  sed -n '3,$p' <<<"$lines" | grep -Fxv -- "$edge" || true
}

# cloudflared_edge_only: disconnect cloudflared from every network but edge
# (for example after `docker network connect <project>_default` by hand).
# Idempotent: does nothing when it is on edge only or not running. Needs COMPOSE.
cloudflared_edge_only() {
  local lines id edge net
  lines="$(cloudflared_networks)"
  [ -n "$lines" ] || return 0
  id="$(sed -n 1p <<<"$lines")"
  edge="$(sed -n 2p <<<"$lines")"
  if ! sed -n '3,$p' <<<"$lines" | grep -Fxq -- "$edge"; then
    echo "WARNING: cloudflared is not on the $edge network; recreating it from both compose files."
    "${COMPOSE[@]}" up -d --no-deps --force-recreate cloudflared || true
    return 0
  fi
  while IFS= read -r net; do
    if [ -z "$net" ] || [ "$net" = "$edge" ]; then continue; fi
    echo "Disconnecting cloudflared from the $net network: it belongs on $edge only (security review E3)."
    docker network disconnect "$net" "$id" \
      || echo "WARNING: could not disconnect cloudflared from $net (sudo docker network disconnect $net $id)." >&2
  done < <(sed -n '3,$p' <<<"$lines")
  return 0
}

# --- The outbound firewall for the containers (D101) -------------------------
# harden-host.sh installs /usr/local/sbin/hoa-egress-firewall (from
# egress-firewall.sh); its timer keeps the rules on the portal's networks.
# After compose creates or recreates networks, the scripts re-apply at once
# rather than within the minute. Nothing happens where it is not installed
# (local development never has it).
EGRESS_FIREWALL_BIN="${HOA_EGRESS_BIN:-/usr/local/sbin/hoa-egress-firewall}"

egress_firewall_refresh() {
  [ -x "$EGRESS_FIREWALL_BIN" ] || return 0
  "$EGRESS_FIREWALL_BIN" apply --quiet \
    || echo "WARNING: the outbound firewall could not be re-applied (sudo hoa-egress-firewall status); its timer tries again each minute." >&2
  return 0
}

# egress_firewall_before_start <project> <compose command...>: where the
# firewall is installed and the project has no networks yet (first start, or
# after `compose down`), create them and the containers without starting
# them, then apply, so no container runs a moment without the rules (review
# EXP-001, 0.46.0). Networks that already exist keep their rules.
egress_firewall_before_start() {
  local project="$1"
  shift
  [ -x "$EGRESS_FIREWALL_BIN" ] || return 0
  if [ -n "$(docker network ls -q --filter "label=com.docker.compose.project=$project" 2>/dev/null)" ]; then
    return 0
  fi
  echo "==> Creating the networks and applying the outbound firewall before anything starts (D101)"
  "$@" up --no-start --remove-orphans \
    || { echo "WARNING: could not create the containers first; the firewall follows within a minute." >&2; return 0; }
  egress_firewall_refresh
}

# egress_firewall_state: "<state> <networks>": active, stale, missing or
# no-networks from the firewall; absent when it is not installed; unknown
# when it cannot tell. Only that shape is printed (it goes to SQL variables).
egress_firewall_state() {
  local out
  if [ ! -x "$EGRESS_FIREWALL_BIN" ]; then echo "absent 0"; return 0; fi
  out="$("$EGRESS_FIREWALL_BIN" status 2>/dev/null | head -1)" || true
  if [[ "$out" =~ ^(active|stale|missing|no-networks)\ ([0-9]{1,3})$ ]]; then
    echo "$out"
  else
    echo "unknown 0"
  fi
}

# install_agent_units <app dir>: the update agent's service and its
# one-minute timer, (re)written and started (start-portal.sh, and the health
# timer's watchdog when the agent has stopped, D136).
install_agent_units() {
  local APP_DIR="$1"
cat > /etc/systemd/system/hoa-portal-agent.service <<UNIT
[Unit]
Description=HOA portal update agent (checks GitHub; installs updates requested on System status)
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/bash $APP_DIR/infra/poc/portal-agent.sh
# The longest run: the image guard (10 minutes), then a restore (30) and its way back (25).
TimeoutStartSec=75min
UNIT
cat > /etc/systemd/system/hoa-portal-agent.timer <<'UNIT'
[Unit]
Description=Run the HOA portal update agent every minute

[Timer]
OnBootSec=2min
OnUnitInactiveSec=1min
AccuracySec=10s

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now hoa-portal-agent.timer >/dev/null
}

# pro_states: "<pro> <livepatch> <kernel>" as three words (D136):
# attached|not-attached|absent, enabled|disabled|unknown, and Livepatch's
# kernel patch state (applied, nothing-to-apply, ...) or unknown.
pro_states() {
  local pro=absent live=unknown kernel=unknown json
  if command -v pro >/dev/null 2>&1; then
    json="$(timeout 20 pro status --format json 2>/dev/null)" || json=""
    read -r pro live <<<"$(python3 -I -c '
import json, sys
try:
    d = json.loads(sys.stdin.read() or "{}")
except ValueError:
    d = {}
live = next((s.get("status", "unknown") for s in d.get("services", []) if s.get("name") == "livepatch"), "unknown")
print("attached" if d.get("attached") else "not-attached", live or "unknown")
' <<<"$json" 2>/dev/null)" || true
  fi
  if command -v canonical-livepatch >/dev/null 2>&1; then
    kernel="$(timeout 20 canonical-livepatch status 2>/dev/null | grep -m1 -oE 'patchState: *[a-z-]+' | awk '{ print $2 }')" || kernel=""
  fi
  printf '%s %s %s\n' "$(tr -cd 'a-z-' <<<"${pro:-absent}" | cut -c1-30)" \
    "$(tr -cd 'a-z-' <<<"${live:-unknown}" | cut -c1-30)" "$(tr -cd 'a-z-' <<<"${kernel:-unknown}" | cut -c1-30)"
}

# pro_attach_with_token_file <file>: attach Ubuntu Pro with the token in
# <file> (from the portal, sealed for the agent, D136) and turn Livepatch on.
# The token goes to pro in an attach-config file (root only), never on a
# command line; the file is shredded afterwards.
pro_attach_with_token_file() {
  local file="$1" token cfg rc=0
  command -v pro >/dev/null 2>&1 || { echo "Ubuntu Pro's client (pro) is not installed." >&2; return 1; }
  IFS= read -r token <"$file" || true
  token="${token//[[:space:]]/}"
  [[ "$token" =~ ^[A-Za-z0-9]{16,64}$ ]] || { echo "Refusing: not an Ubuntu Pro token." >&2; return 3; }
  cfg="$(mktemp "$(dirname "$file")/pro-attach.XXXXXX")"; chmod 600 "$cfg"
  printf 'token: %s\nenable_services:\n  - livepatch\n' "$token" >"$cfg"
  unset token
  if ! pro status --format json 2>/dev/null | grep -q '"attached": *true'; then
    timeout 300 pro attach --attach-config "$cfg" >/dev/null 2>&1 || rc=$?
  fi
  shred -u "$cfg" 2>/dev/null || rm -f "$cfg"
  [ "$rc" -eq 0 ] || { echo "ERROR: Ubuntu Pro did not accept the token (exit $rc); see pro status." >&2; return 1; }
  # Already enabled is fine: `pro enable` fails then (the false "could not be
  # enabled" fixed on the main branch), so ask first.
  read -r _ live _ <<<"$(pro_states)"
  [ "$live" = enabled ] && return 0
  timeout 300 pro enable livepatch --assume-yes >/dev/null 2>&1 \
    || { echo "ERROR: Livepatch could not be enabled; see pro status." >&2; return 1; }
}

# --- The image kept for going back (0.88.0) -----------------------------------------------
# Every update builds a new oak-creek-portal:local. The one that ran until
# then is kept as oak-creek-portal:previous (exactly one image back; older
# ones go with free-disk.sh). Docker 29's image store drops an image the
# moment its last tag moves, so hold_previous_image puts a second tag on it
# before the build, and keep_previous_image moves :previous onto it only when
# the build made a different image (a rebuild of the same code keeps the
# :previous there was). Identified by these tags only, never by guessing.
PORTAL_IMAGE_REPO=oak-creek-portal
hold_previous_image() {
  HELD_IMAGE="$(docker image inspect --format '{{.Id}}' "$PORTAL_IMAGE_REPO:local" 2>/dev/null || true)"
  [[ "$HELD_IMAGE" =~ ^sha256:[0-9a-f]{64}$ ]] || { HELD_IMAGE=""; return 0; }
  docker tag "$HELD_IMAGE" "$PORTAL_IMAGE_REPO:building-from" >/dev/null 2>&1 || HELD_IMAGE=""
  return 0
}
keep_previous_image() {
  local now
  [ -n "${HELD_IMAGE:-}" ] || return 0
  now="$(docker image inspect --format '{{.Id}}' "$PORTAL_IMAGE_REPO:local" 2>/dev/null || true)"
  if [ -n "$now" ] && [ "$now" != "$HELD_IMAGE" ]; then
    docker tag "$HELD_IMAGE" "$PORTAL_IMAGE_REPO:previous" >/dev/null 2>&1 \
      && echo "Kept the image that ran until now as $PORTAL_IMAGE_REPO:previous (for going back)"
  fi
  # Only the extra tag goes; the image stays under :local or :previous.
  docker image rm "$PORTAL_IMAGE_REPO:building-from" >/dev/null 2>&1 || true
  return 0
}

# --- The image guard (D-TUNNEL-GUARD, D-UPDATES) -----------------------------
# infra/poc/image-guard.sh watches the pinned service images after updates.
# Its state is in $IMAGE_GUARD_DIR/<service>/: the last image that was healthy
# (last-good) and, after a new one failed, hold.yml: a compose file that puts
# last-good back. Every portal script adds the holds to its compose command
# (image_holds_apply), so no restart or update brings a failing image back.
IMAGE_GUARD_DIR="${IMAGE_GUARD_DIR:-/var/lib/hoa-portal/image-guard}"
# The services whose image goes back by itself (stateless), and each one's
# image repository. Postgres and the file store hold data: watched only.
GUARD_ROLLBACK_SERVICES=(cloudflared clamav)
# shellcheck disable=SC2034  # read by image-guard.sh
GUARD_WATCH_SERVICES=(postgres seaweedfs)

# guard_repo <service>: the image repository the compose files pin for it.
guard_repo() {
  case "$1" in
    cloudflared) echo "cloudflare/cloudflared" ;;
    clamav) echo "clamav/clamav" ;;
    postgres) echo "postgres" ;;
    seaweedfs) echo "chrislusf/seaweedfs" ;;
    *) return 1 ;;
  esac
}

# guard_ref_ok <service> <ref>: true for that service's pinned reference only
# (its repository, a plain tag, a sha256 digest).
guard_ref_ok() {
  local repo
  repo="$(guard_repo "$1")" || return 1
  [[ "${2:-}" =~ ^[a-z0-9/._-]+:[A-Za-z0-9._-]{1,40}@sha256:[0-9a-f]{64}$ ]] || return 1
  [ "${2%%:*}" = "$repo" ]
}

# guard_version <service> <ref>: the tag in a pinned reference.
guard_version() {
  local ref="${2:-}"
  guard_ref_ok "$1" "$ref" || return 1
  ref="${ref%%@*}"
  printf '%s\n' "${ref##*:}"
}

# guard_pinned <service>: the image the checkout's compose files pin for it.
guard_pinned() {
  local repo ref dir="${APP_DIR:-.}"
  repo="$(guard_repo "$1")" || return 1
  ref="$(cat "$dir/docker-compose.yml" "$dir/docker-compose.tunnel.yml" 2>/dev/null \
    | sed -nE "s#^[[:space:]]+image:[[:space:]]*(${repo//./\\.}:[^[:space:]\#]+).*#\\1#p" | head -1)" || true
  guard_ref_ok "$1" "$ref" || return 1
  printf '%s\n' "$ref"
}

# guard_hold_ref <service>: the image <service>'s hold file puts back, only
# when the file is exactly what image-guard.sh writes (comments, three lines).
guard_hold_ref() {
  local svc="$1" file="$IMAGE_GUARD_DIR/$1/hold.yml" body ref
  [ -f "$file" ] || return 1
  body="$(grep -v -e '^#' -e '^[[:space:]]*$' "$file" 2>/dev/null | head -4)" || return 1
  ref="$(sed -n '3s/^    image: //p' <<<"$body")"
  [ "$(sed -n 1p <<<"$body")" = "services:" ] || return 1
  [ "$(sed -n 2p <<<"$body")" = "  $svc:" ] || return 1
  [ -z "$(sed -n 4p <<<"$body")" ] || return 1
  guard_ref_ok "$svc" "$ref" || return 1
  printf '%s\n' "$ref"
}

# guard_hold_write <service> <ref>: write its hold.yml (atomic rename).
guard_hold_write() {
  local svc="$1" ref="$2" dir="$IMAGE_GUARD_DIR/$1" tmp
  guard_ref_ok "$svc" "$ref" || return 1
  install -d -m 755 "$dir"
  tmp="$(mktemp "$dir/.hold.XXXXXX")"
  printf '%s\n' \
    "# Written by infra/poc/image-guard.sh: the newer $svc image was not healthy," \
    "# so the last one that was is put back. Removed by itself when a newer" \
    "# image arrives with an update, or after 7 days to try again." \
    "services:" "  $svc:" "    image: $ref" >"$tmp"
  chmod 644 "$tmp"
  mv -f "$tmp" "$dir/hold.yml"
}

# The body of a lifted hold: a compose file that changes nothing. A lifted
# hold.yml is rewritten to this, never deleted, because a script that started
# while it held (update-portal.sh, portal-agent.sh) still names the file in its
# compose command, and compose refuses a missing file.
GUARD_HOLD_LIFTED="services: {}"

# guard_hold_lifted <service>: true when its hold.yml is a lifted (empty) one.
guard_hold_lifted() {
  local body
  body="$(grep -v -e '^#' -e '^[[:space:]]*$' "$IMAGE_GUARD_DIR/$1/hold.yml" 2>/dev/null | head -2)" || return 1
  [ "$body" = "$GUARD_HOLD_LIFTED" ]
}

# guard_hold_clear <service>: forget its hold (and what failed). An existing
# hold.yml becomes an empty compose file (atomic rename), so a running
# script's compose command that names it keeps working.
guard_hold_clear() {
  local dir="$IMAGE_GUARD_DIR/$1" tmp
  rm -f "$dir/failed" "$dir/held-at"
  [ -e "$dir/hold.yml" ] || return 0
  guard_hold_lifted "$1" && return 0
  tmp="$(mktemp "$dir/.hold.XXXXXX")" || { rm -f "$dir/hold.yml"; return 0; }
  printf '%s\n' "# Written by infra/poc/image-guard.sh: the hold was lifted; this file changes nothing." \
    "$GUARD_HOLD_LIFTED" >"$tmp"
  chmod 644 "$tmp"
  mv -f "$tmp" "$dir/hold.yml"
}

# A restore that failed and could not be put back leaves the database half restored: neither
# the old portal nor the backup. restore-portal.sh writes this file before it empties the
# database (the stamp of the safety backup) and removes it once the database is whole again;
# until then nothing else starts web or the worker (#580).
RESTORE_MARKER="${HOA_RESTORE_MARKER:-/var/lib/hoa-portal/restore-unfinished}"
half_restored() { [ -e "$RESTORE_MARKER" ]; }
# mark_half_restored [safety stamp]: before the database is emptied, so a power cut halfway
# leaves it too. A write that fails (a full disk) leaves the marker that is there as it was.
mark_half_restored() {
  install -d -m 755 "$(dirname "$RESTORE_MARKER")" \
    && (umask 077; printf '%s\n' "${1:-}" >"$RESTORE_MARKER.new") \
    && mv -f "$RESTORE_MARKER.new" "$RESTORE_MARKER"
}
half_restored_words() {
  local stamp
  stamp="$(head -c 64 "$RESTORE_MARKER" 2>/dev/null | LC_ALL=C tr -cd '0-9TZ-')" || true
  echo "a restore did not finish and the database is only half restored. Put the portal back first: sudo bash /opt/hoa-portal/infra/poc/restore-portal.sh --local ${stamp:-<safety stamp>} (docs/runbook.md)."
}
# refuse_half_restored: for every script that starts web or the worker, or changes the
# settings they then start with. Asked here, as each of them loads this file.
refuse_half_restored() {
  if half_restored; then echo "Refusing: $(half_restored_words)" >&2; exit 1; fi
}
case "${0##*/}" in
  start-portal.sh | restart-portal.sh | make-production.sh | refresh-test-copy.sh | reseed-demo.sh \
    | server-secrets.sh | set-bounce-mailbox.sh | set-portal-address.sh | set-ses.sh \
    | set-smtp2go.sh | set-stripe-key.sh | set-usps.sh | set-vendor-key.sh) refuse_half_restored ;;
esac

# drain_worker (D-JOB-TIMES): stop the background worker once the jobs it is running have
# finished, so no restart cuts one off. It can take a job until it is told to stop, none after;
# what comes due then starts with it again. The portal says how long to wait (five minutes when
# only hung jobs run; an idle worker stops at once). The marker makes the server agent start it again should the caller not get that far
# (a failure, a power cut, the server's own restart). Needs COMPOSE.
WORKER_DRAINED="${HOA_WORKER_DRAINED:-/var/lib/hoa-portal/worker-drained}"
drain_worker() {
  local id secs
  id="$("${COMPOSE[@]}" ps -q worker </dev/null 2>/dev/null | head -1 | tr -cd '0-9a-f')" || true
  [ -n "$id" ] || return 0
  # A release from before this command, or a worker that doesn't answer: ten minutes.
  secs="$(timeout 90 "${COMPOSE[@]}" exec -T worker python manage.py worker_drain_seconds \
    </dev/null 2>/dev/null | tail -1 | tr -cd '0-9' | cut -c1-5)" || secs=""
  if [ -z "$secs" ] || [ "$secs" -lt 10 ] || [ "$secs" -gt 1200 ]; then secs=600; fi
  # Who stopped it, and in which run of the server: the agent leaves the worker alone while
  # that script is still at it (resume_left_worker).
  { mkdir -p "$(dirname "$WORKER_DRAINED")" && echo "$$ $(boot_id)" >"$WORKER_DRAINED"; } 2>/dev/null || return 0
  echo "==> Letting the background jobs that are running finish (at most $secs seconds)"
  "${COMPOSE[@]}" stop -t "$secs" worker </dev/null >/dev/null 2>&1 || true
}
boot_id() { tr -cd '0-9a-f-' 2>/dev/null </proc/sys/kernel/random/boot_id || true; }
# resume_worker: start it again after a drain (nothing when none was made).
resume_worker() {
  [ -e "$WORKER_DRAINED" ] || return 0
  ! half_restored || return 0
  "${COMPOSE[@]}" start worker </dev/null >/dev/null 2>&1 || return 1
  rm -f "$WORKER_DRAINED"
}

# resume_left_worker (the agent): resume_worker, once the script that stopped it is gone.
resume_left_worker() {
  local pid="" boot=""
  read -r pid boot 2>/dev/null <"$WORKER_DRAINED" || true
  if [[ "$pid" =~ ^[0-9]+$ ]] && [ "$boot" = "$(boot_id)" ] && kill -0 "$pid" 2>/dev/null; then return 0; fi
  resume_worker
}

# image_holds_apply: add each service's hold.yml to COMPOSE while it holds an
# image back. A hold on an image the checkout no longer pins (a newer one came
# with an update) is dropped instead, so the new one is tried. Needs COMPOSE.
image_holds_apply() {
  local svc hold failed pinned
  for svc in "${GUARD_ROLLBACK_SERVICES[@]}"; do
    hold="$IMAGE_GUARD_DIR/$svc/hold.yml"
    [ -e "$hold" ] || continue
    guard_hold_lifted "$svc" && continue
    if ! guard_hold_ref "$svc" >/dev/null; then
      echo "WARNING: ignoring $hold: it is not a hold written by image-guard.sh." >&2
      continue
    fi
    failed="$(head -c 300 "$IMAGE_GUARD_DIR/$svc/failed" 2>/dev/null | head -1)" || true
    pinned="$(guard_pinned "$svc")" || pinned=""
    if [ -n "$pinned" ] && [ "$failed" != "$pinned" ]; then
      echo "A newer $svc image ($(guard_version "$svc" "$pinned")) came with this update: trying it (the hold on the one that failed is lifted)."
      guard_hold_clear "$svc"
      continue
    fi
    COMPOSE+=(-f "$hold")
  done
  return 0
}

# guard_value <key> <allowed characters>  (stdin: one of image-guard.sh's
# report line): that key's value, reduced to the characters given, at most 40.
guard_value() {
  local line word words=()
  line="$(head -c 1000 | head -1)" || true
  read -ra words <<<"$line" || true
  for word in "${words[@]}"; do
    if [ "${word%%=*}" = "$1" ]; then
      word="$(printf '%s' "${word#*=}" | tr -cd "$2")"
      printf '%s' "${word:0:40}"
      return 0
    fi
  done
  return 0
}
