# Security review: release 0.106.0

Release 0.106.0 is the owner's 2026-12-13 polish list: mailed PDFs on letter portrait sheets (the PostGrid page-size refusal), My account in the owner's order, one Pay now, waiting tags, no page-purpose boxes, setup wizard alignment and dollar separators, free-text citations, insurance upload-first with advisory minimums, budget Difference, the lot map on the directory, the Minutes link, Join live meeting, no re-check during a live meeting (D-LIVE-SESSION) and Make this a motion. Three reviewers (bugs, exposure, claims) on `git diff v0.105.0..HEAD`.

**Counts (merged):** high 0, medium 2, low 13, info 6. 13 of 14 claims held (CLM-006 held with a wording note). bandit is clean on the changed files; pip-audit runs in CI's ci stage.

## Fixed in this release

- **BUG-001 (medium):** the Waiting for you tag came from the item's tone, so undated items (a disputed phone vote, a reconciliation alert) read Overdue. The tag now comes from the item's date (`core.waiting_strip.due_status`).
- **BUG-003 (medium):** a bank payment covering the whole balance still left the home's item overdue in My items and the counts. It is now listed without a due date, in the info tone, saying the payment is processing.
- **BUG-002 (low):** a balance due today was tagged Overdue; only a date before today is.
- **BUG-004 / EXP-008 (low):** `covers_balance` counted the card surcharge; it counts what reaches the account.
- **BUG-005 / BUG-006 (low):** the dollar script reshaped malformed text ("1e5" into "15") and the server read "12 34" as 1234. The script leaves anything but a plain amount as typed, and `parse_cents` takes commas only as thousands separators and one leading "$".
- **BUG-008 (low):** a configuration import with a non-text rule key was a server error; it is refused cleanly.
- **BUG-011 (info):** the Minutes button goes to the file only when the document has one, else to the document page.
- **EXP-002 (low):** a check-in let through on the session's sign-in ends with the meeting's live window.
- **EXP-004 (low):** a meeting marked held or canceled no longer counts as live for the exemption.
- **EXP-005 (info):** when the owner-vote rule asks for no fresh check, the audit basis is empty, not `live_session`.
- **CLM (docs):** D-LIVE-SESSION, D-INSURANCE-ADVISORY and D-OWNER-POLISH entries in `docs/decisions.md`; `docs/claude/security.md` updated.

## For the owner

- **EXP-001 (low):** a board session can create and start a meeting at once, switching the exemption on; with a quorum of one that session alone carries a decision. Part of the D-LIVE-SESSION choice put to the owner.
- **EXP-003 (low):** a passkey or app removed during the 12 hours still counts for the exemption until the session ends. Queued.

## Queued (low / info)

- BUG-007: a turned or shrunk page loses its links and form values (letters are printed, so nothing is lost on paper). EXP-007: no page cap on the page-turning step (scanned board uploads only). BUG-009: `citation_problem`'s `silent` argument is unused (no effect). BUG-010: an insurance card with only "Not required" answers says "Advisory only" over an empty list. EXP-006: the check-in row keeps the method, the audit the basis. EXP-009: more exemption edge-case tests.
