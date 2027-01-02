# Security review: release 0.243.1 (`main...claude/project-thread-8oopua`)

The steps that open the off-site storage run in a container of their own instead of inside the background worker, and an upload that fails is tried once more. No migration, page, dependency or outbound host.

Three fresh read-only reviewers (bugs, claims, exposure) read the release on 2027-01-02 (UTC). **Counts:** critical 0, high 0, medium 0, low 8, info 3. The claims reviewer read backups, the off-site lock, worker keys, restore, the recovery test and the masked copy in full and spot-checked three more claims; the 12 claims checked held. This was not a full audit of the whole portal. bandit and pip-audit ran clean.

## Fixed

- **A failed question is not a "no":** whether off-site storage is set up has its own exit code for "no". A container that can't start makes the backup try the copy and report the failure, instead of passing without an off-site copy.
- **The worker's state:** a one-off container no longer makes a stopped worker count as running.
- **The second try:** it takes a file of the same size that is there already, because the bucket's lock lets nothing replace it.
- **The masked test copy:** the download that opens it runs inside the worker, as before, so nothing of it reaches Docker's log.

## Second round

One fresh reader checked those fixes: low 2. A database that is away no longer reads as "no off-site bucket" (fixed). Accepted and written down in D-OFFSITE-OWN-MEMORY: while an update that stopped halfway leaves the release before this one running, a server without a bucket reports a failed off-site copy.

## Left for catch-up (#838)

- `restore-drill.sh --from-offsite` run by hand while the portal is down makes the portal's network before the outbound firewall covers it.

Accepted: a step stopped at its time limit can finish by itself in the background, as before.
