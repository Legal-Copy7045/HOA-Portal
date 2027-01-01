# Security review: release 0.240.0 (`main...claude/project-thread-rb7l1l`)

Each server fetches the portal's code with a key of its own (D-CODE-KEY): the server scripts (`infra/poc/lib.sh`, `portal-agent.sh`, `install.sh`, `update-portal.sh`), the Portal update card, the emergency sheet and the guides. Migration core 0062 adds three columns. No new page, no dependency changed.

Five fresh read-only reviewers read the release on 2027-01-01 (UTC): bugs and line-level logic on the whole change, one on the fixes, then exposure and claims on the result. **Counts:** critical 0, high 0, medium 5, low 12, info 4 (the same finding from two reviewers counted once). All are fixed before anything was released.

## Fixed

- **The nightly file check (medium):** the key check rewrote a file under /etc every 15 minutes, so the sysadmins would have had an alert every night. Nothing is written now unless it changes.
- **The GitHub line (medium):** marked "we don't have one" earlier, it stayed off the emergency sheet, which now needs it.
- **A release, never main (medium; CLM-048):** the clone a new server starts from goes to the newest release before anything on the server is changed.
- **A stray word in place of a command (medium)** in the header of `provision-vm.sh`.
- **A working key stays (medium, low):** a new key is tried from a folder of its own, and takes over only when GitHub accepts it, on an installed server and on a new one.
- **Plain words:** a refused key, and a server that can't prove to be GitHub, each say so on the card and when an install stops, instead of blaming the network. Only ssh's and GitHub's own words count.
- **Smaller:** the link to the release notes, port 443 in the printed commands, a hand-placed GitHub host key also counts for a key that is tried, the key's folder is in the audit rules, and the recovery guides no longer name the old install command or an install without GitHub that could not work.

## Checked

The private half never leaves the server: only the public half reaches the database and the page, and only sysadmins see it. GitHub must show the pinned Ed25519 host key, whose fingerprint matches the one GitHub publishes. The 14 claims the change touches hold. bandit and pip-audit report nothing beyond the recorded exception. Not tried against the real GitHub: that is the manual check MAN-1830.
