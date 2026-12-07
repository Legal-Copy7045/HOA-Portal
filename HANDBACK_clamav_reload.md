# Handback: B083 signature updates do not reach clamd

Branch `claude/b083-clamav-reload` (from main at 0.81.1). No PR. VERSION, CHANGELOG.md, CLAUDE.md,
regression/ids, regression/manual.yaml and RUNS.md are unchanged.

## Root cause

It is a start-up race in the image's own entrypoint (`/init`). The repo's clamd.conf is not the cause.

1. `/init` in clamav/clamav:1.5.5 (the pinned digest `sha256:64e30c0b…`; upstream
   `Dockerfile` and `scripts/docker-entrypoint.sh` at tag `clamav-1.5.5`, read from the image itself)
   starts `freshclam --daemon --checks=$FRESHCLAM_CHECKS` and `clamd --foreground` **at the same
   time**. The image ships its own signatures (daily 28191, built on 22 Nov), so the "initial
   download" step is skipped, and freshclam's first check runs immediately.
2. clamd opens its sockets only **after** it has loaded the database (about 15 s in this container,
   a minute or more on the 4 GB VM). freshclam's first download (28191 -> 28204) finished during that
   load. Its `NotifyClamd /etc/clamav/clamd.conf` read our file correctly and tried
   `/tmp/clamd.sock`, which did not exist yet: "Clamd was NOT notified: … No such file or directory".
3. clamd's SelfCheck takes its baseline of the database folder (`cl_statinidir`) **after** the load,
   so the baseline already included the new daily.cld. Every 10 minutes it saw "no change" ("Database
   status OK") and never reloaded. clamd kept scanning with 28191 in memory until freshclam's next
   download (12 h later with `FRESHCLAM_CHECKS=2`). Every container start or recreate (image updates,
   server restarts) can repeat this.

Answers to the three questions:

- **(a) The socket.** clamd does create `/tmp/clamd.sock`, which is also the image's own default.
  The image's default clamd.conf is exactly LogFile, LogTime, LocalSocket /tmp/clamd.sock (listed
  twice), TCPSocket 3310 and User clamav. The mounted file dropped nothing. The socket was simply
  not there *yet* when freshclam notified, because clamd was still loading.
- **(b) Who gets notified.** The image's freshclam.conf has `NotifyClamd /etc/clamav/clamd.conf`,
  which is our mounted file, so the notice goes to `/tmp/clamd.sock`. That is correct, and no
  freshclam.conf mount is needed.
- **(c) Why SelfCheck missed it.** Both programs use the same DatabaseDirectory
  (`/var/lib/clamav`, compiled in). SelfCheck missed the change because of the baseline timing
  described above, not because they read different folders.

### Reproduced with the real image (Docker in this container, pinned digest)

- Start-up order from `docker logs -t`: "Starting Freshclamd" and "Starting ClamAV" in the same
  millisecond. freshclam checked at once. clamd's socket appeared 14 s later.
- The race itself (SelfCheck set to 15 s): I swapped daily.cvd for a newer-dated daily.cld while
  clamd was loading. Afterwards SelfCheck reported "Database status OK" on every run with no reload.
  The same change made *after* the load gave "Database modification detected. Forcing reload". This
  matches the field log exactly.
- The container can't reach database.clamav.net from here (no DNS, and the proxy refuses it), so I
  could not test a real signed download.

## Fix

1. **`docker/clamav/clamd.conf`**: now a complete, explicit file. It has the image's defaults plus
   DatabaseDirectory `/var/lib/clamav`, TemporaryDirectory `/tmp`, LocalSocket `/tmp/clamd.sock`
   (the path the entrypoint waits for and freshclam notifies), TCPSocket 3310 (the portal),
   User clamav, Foreground yes, SelfCheck 600, and ConcurrentDatabaseReload no (D26 kept).
   `clamconf -n` with the real image accepts it. This makes the config explicit; it does not change
   behaviour on its own.
2. **The root-cause fix: `docker/clamav/clamd-check.sh`**, mounted read-only at
   `/opt/portal/clamd-check.sh`. It is now the clamav healthcheck in `docker-compose.tunnel.yml`
   (still every 5 min) and replaces the image's `clamdcheck.sh`.
   - It answers PING exactly as the image's check did, and fails the same way.
   - It reads the loaded daily version (`VERSION` on 3310) and the on-disk version (the 512-byte
     header of daily.cld/daily.cvd; no signature verification, so it is cheap).
   - When the file on disk is newer and at least 2 minutes old (so freshclam's own notice has had
     its chance), it sends `RELOAD`. That is an in-place reload (D26), and clamd.log shows it.
   - A loaded version that can't be read is ignored. That covers 4294967295, which clamd reports
     after a failed reload, so it can't cause a reload loop.
   - With the real image: the check printed "daily 28191 loaded, 28204 on disk: reload requested",
     and clamd logged "Reading databases…". The reload then failed only because my forged file was
     not signed (expected).
   - Worst case after a start-up race is now about 7 minutes plus the reload, instead of 12 h.
   - No image change and no change to the entrypoint. The pin is unchanged.
3. **Portal health line** (`core/health.py::_signatures`): when signatures are more than 3 days
   old it now says "Signatures are N days old: downloads are failing or were not loaded (Server
   tasks, Restart the server, loads what was downloaded)". The old manual advice was "Restart the
   portal", but that restarts only web and worker, not clamav.
   - I did **not** add a portal-side check of the expected version. The portal can't see the
     scanner's disk, and the latest version is only published in DNS (current.cvd.clamav.net), which
     would add an outbound dependency. The container-side comparison is the exact one.
   - Alternative considered and not done: a separate freshclam container that starts after clamd is
     healthy. It removes the race at its source, but it adds a service, a pin and installer changes.

## Tests

- New `core/tests/test_clamav_config.py`:
  - Pins the conf's lines exactly, with no duplicates.
  - Pins the clamav service's mounts and the healthcheck, and that `clamdcheck.sh` is gone.
  - Runs `clamd-check.sh` against a fake `nc`. Cases: not answering (fails), versions match (no
    reload), missed download (one RELOAD), newest of .cld and .cvd, a fresh download left to
    freshclam, no newer file / same / older (no reload), and a garbled loaded version (no reload).
  - Checks the stale-signature health wording and the healthy line.
- The existing `core/tests/test_backups.py::test_scanner_reloads_in_place` still passes.
- Results (local Postgres 16):
  - `core/tests/test_clamav_config.py`: 12 passed.
  - `core/tests/test_backups.py`: 10 passed.
  - `core/tests/test_resources_and_scanner.py`: 6 passed.
  - `core/tests/test_production_settings.py`: 44 passed.
  - `regression/tests/test_simulation.py -k "clamd or scanner or outbound"`: 1 passed.
  - `python3 regression/run.py --stage ci`: 14 passed, 0 failing.
  - Bandit flagged the container `/tmp` paths in the new test; they are now marked
    `# nosec B108`.
  - Not run: the one-month simulation smoke test (`test_a_one_month_smoke_run_keeps_every_invariant`).
    I stopped it after about 25 minutes. It doesn't touch this change; CI runs it.
  - Each local pytest run spends about 6 minutes building the test database.

## Docs and catalogue

- `docs/claude/operations.md`: a new "Signature updates (B083)" bullet.
- `docs/manual/sysadmin-setup.md`: the Malware scanner health row (loads within about 10 minutes;
  stale means downloads fail; Restart the server).
- `docs/runbook.md`: the stuck-files steps, with how to see the loaded daily number.
- `regression/catalogue/clamav_reload.yaml`: unit matches only. New IDs and the manual check are
  left to the coordinator.

## Manual check (for regression/manual.yaml)

- **key:** `scanner loads signature updates without a restart`
- **check:** On the VM, after a freshclam update, `clamdscan --version` shows the new daily number
  within about 10 minutes without a restart, and clamd.log shows a reload.
- **steps:**
  1. `dc up -d --force-recreate clamav`.
  2. Watch `dc logs -f clamav` for freshclam's "daily.cld updated" (often at start; otherwise at the
     next check).
  3. Within about 10 minutes, check that `dc exec clamav clamdscan --version` shows that daily
     number, and that `dc exec clamav tail /var/log/clamav/clamd.log` shows "Reading databases" /
     "Database correctly reloaded".
  4. `docker inspect --format '{{json .State.Health}}' <clamav container>` shows "reload requested"
     when the check did it.
  5. System status → Malware scanning shows signatures under 3 days old.
  6. `docker stats` during the reload shows about one signature copy (D26).
