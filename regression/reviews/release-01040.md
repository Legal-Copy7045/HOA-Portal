# Security review: release 0.104.0

Release 0.104.0 is the setup wizard redesign B3-B5 (the required path first, the two long steps split, one row per setting, group defaults and matching proposals in one press) and the 0.103.0 review's queued items BUG-005 (owner decision: a vote about a typed matter cannot be General), EXP-003 (single-use workbook preview) and SEC-003 (register signing in coverage, with a waited fallback) (PR 157).

**Counts (merged):** high 0, medium 1, low 4, info 2. 52 of 52 claims held. bandit, pip-audit and gitleaks are clean.

## Fixed in this release

- **BUG-001 / EXP-001 (medium):** a live meeting's "send to owners" opened the owner vote as General, so the new wording check refused an item about a typed matter and the board's vote could not close. The owner vote now takes the type its wording names; a Bylaws amendment (voted only at a noticed owners' meeting, § 5306(a)(6)(ii)) is refused before the board votes.
- **BUG-002 (low):** the wording check matched ordinary wordings ("terminate the landscaping contract", "reject the late bid ... budget", "amend the parking rules adopted under the Declaration"). The patterns now need the typed matter as the object, within three words.
- **BUG-003 (low):** a split step took its old step's state in every run, so saving Meetings marked Votes and elections done. A one-time migration (community 0051) copies each run's old-step record to the new steps; from then on each step keeps its own records.
- **BUG-004 / EXP-002 (low):** the register's waited fallback counted from the month's end, so a late payment let another officer sign at once. It counts from the later of the month's end and the newest payment recorded in the month.
- **EXP-003 (low):** the single-use mark lived only in the size-capped database cache. The import's audit row now carries the preview's id (a hash), and a confirm is refused when one exists.
- **BUG-005 (info):** a preview without its one-time id now says it has expired.

## Queued (docs/claude/roadmap.md)

- **EXP-004 (info):** the wording check refuses only General; a typed matter filed under another, lower type is not caught. Owner decision whether to refuse any type other than the one named.
