# Security review: release 0.179.0 (`5237a448..claude/project-thread-og9zjj`)

Release 0.179.0 holds Add a document, the invoices entered from outside services' real monthly bills, and PostGrid's uploaded bill.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.178.0; the whole codebase was audited for 0.177.0 the same day. A line-level logic pass ran beside them. Two more fresh reviewers (design and logic) then read the corrections. The parts had their own reviews while they were built. The record is `regression/reviews/stand-in/claude-project-thread-og9zjj.json`.

**Counts:** critical 0, high 0, medium 5 reports of 4 faults (all fixed), the rest low (all fixed). 52 of the 53 claims this change can affect held; the one that did not is BUG-001 below. bandit is clean, gitleaks finds nothing in the change, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **BUG-001 (medium), SEC-001, SIR-505:** filing a paper letter from one's own household was refused, but the refusal's audit record was rolled back with the form. It is now checked first and stays recorded.
- **BUG-002, EXP-001 (medium):** a held service bill entered anyway now carries the duplicate warning to whoever approves it.
- **SIR-501 (medium), BUG-003:** "It's the same bill" matched every invoice it looked like, so the next month's bill could be entered twice. The person now picks the one it is.
- **SIR-502 (medium):** a Cloudflare period starting on the last day of a short month could count as closed too early.
- **SEC-002 (low):** a vendor added from Outside service costs waits for the board's approval when Vendor onboarding is on.
- **EXP-002 (low, both rounds):** what looks wrong on PostGrid's bill, or that it could not be read, reaches the approver.
- **EXP-003 (low, both rounds):** the first pages sent to Google Gemini no longer bring along pictures, patterns or masks that only later pages show.
- **EXP-004, EXP-005 (low):** the portal's own page is recorded as the portal's, and it stops entering bills in the name of someone who left the board.
- **SIR-603, SIR-704 (low):** a "paid plan" answer counts only for the Gemini key the page asked about.
- **SIR-503, SIR-504, SIR-506 to SIR-510, SIR-702, SIR-703, SIR-706, SIR-707 (low):** a held bill is entered only for the amount shown, and an uploaded file keeps its place when a vendor is chosen, an email is sent or a page is left.

## Final round, on top of 0.178.0

Two fresh reviewers read the release rebuilt on 0.178.0, with the small points of CodeRabbit's review corrected. **Counts:** critical 0, high 0, medium 1, low 5 reports of 4 faults, info 1.

- **SIR-801 (medium):** a Cloudflare bill whose charges stopped early in its period now becomes final, so its invoice is entered.
- **EXP-003, SIR-001 (low):** a drawn font no longer brings along pictures of later pages, and keeps the ones its letters use.
- **SIR-002 (low):** another or unclear payee on PostGrid's bill is shown and reaches the approver.
- **SIR-003 (low):** a work order still opens when its added quote was given another place meanwhile.
- **SIR-803 (low):** a renamed vendor waiting for approval stays chosen.
- Left for a catch-up release (#617): SIR-004, and what remains of CodeRabbit's points.
