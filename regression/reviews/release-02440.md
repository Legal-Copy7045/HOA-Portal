# Security review: release 0.244.0 (`main...claude/project-thread-8t19cq`)

Emails in the reader's own colors, the contact card's name and picture, a to-do to review the text settings, and the Inbox's kept sort. One migration (accounts 0030, a display choice). No dependency, outbound host or anonymous page.

Three fresh read-only reviewers (bugs, claims, exposure) read the release on 2027-01-02 (UTC), after six rounds of two reviewers on its parts. **Counts:** critical 0, high 0, medium 0, low 1, info 3. All 53 claims held: the release's code was read in full, the rest by targeted reading and scripts, not line by line. Nothing ran against a live site. bandit and pip-audit ran clean.

## Accepted

- The Inbox's sort is saved on a GET, so a link from another site could change a signed-in person's own display order (written down in D-INBOX-SORT).

## Left for catch-up (#838), older than this release

- Low: applying an account's credit to a written-off debt doesn't subtract credit already promised to a refund (`ledger/writeoffs.py`).
- Info: two outdated comments, on the HSTS time in `docker-compose.tunnel.yml` and the lock time in `core/kek_rotation.py`.
