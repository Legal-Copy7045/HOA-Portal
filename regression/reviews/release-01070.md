# Security review: release 0.107.0 (`58a21c3...claude/project-thread-kwdrgx`)

Release 0.107.0 (owner 2026-12-13): Documents for this home on each home's page (D-HOME-DOCS), corrected resale certificates (D-RESALE-CORRECT) and the certificate's history (D-RESALE-HISTORY). Three independent read-only reviewers (bugs, claims, exposure) on the release diff from `run.py brief` (full audit: a new minor version).

**Counts:** high 0, medium 1, low 10, info 3. All 52 claims held. bandit 0 issues, pip-audit clean.

## Fixed in 0.107.0

- **EXP-001 / BUG-006 (medium / low):** a buyer's Documents for this home listed the seller's notice letter and photos for a violation still open (the buyer inherits the condition to cure). Owners' list is now their own period only; the inherited violation stays on its own page. Test `test_a_sellers_open_violation_stays_off_the_buyers_list`.
- **SEC-001 / EXP-003:** the correction draft (`?preview=1`) now follows the page's own-matter rule (D65). Test `test_no_correction_draft_on_ones_own_homes_certificate`.
- **SEC-002:** a certificate download is on the history only once the stored file was served.
- **SEC-003 / BUG-003 / BUG-002:** a Paper mail mailing keeps the certificate number it was made for, prints that certificate and records it (at the mailed moment) when marked mailed. Test `test_a_mailing_prepared_before_a_correction_records_the_certificate_it_holds`.
- **SEC-004:** a board member's own home (the sole board member too) reads as the homeowner's view (`conflicts.is_own`).
- **BUG-001:** the five days shown run from the later of the issue date and today.
- **BUG-004:** correcting a certificate issued before 0.107.0 without a stored copy is still certificate 2 with the correction lines.
- **BUG-005:** a new certificate is prefilled from the last certificate's printed answers.
- **BUG-007:** certificates read in one query on the home page.

## Queued

- **EXP-002 (low, pre-existing):** owner eras split by calendar date, so a seller's record made on the closing day falls into the buyer's period. Needs the transfer's recorded moment; queued in the roadmap.
- **BUG-002 (part):** the person who marked a mailing as mailed is not shown on the certificate history (the entry reads "automatic").
