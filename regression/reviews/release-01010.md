# Security review: release 0.101.0

Release 0.101.0 merges the owner's asks of 2026-12-12: PRs 138 (letters by mail), 139 (ARC permit box), 140 (Possible double payments), 141 (ARC acknowledgment and appeals), 142 (D-NEEDS links and resale answers per certificate), 144 (waiting approvals reach the board), 145 (combined mailings), 146 (spacing and alignment), 147 (month-end statements), 148 (live meeting QR fixes), 149 (People "Last seen"), 150 (budget assessment split), 151 (bring forward an item), and the weekly guide pictures change. The review ran on 2026-12-12 with three independent read-only reviewers (bugs, claims, exposure) from `run.py brief` (full audit: 0.101 is a new minor version), on the merge of PRs 138 to 147, 149 and 150; PRs 148 and 151 (live meeting pages only) were merged after it and are covered by their own branch reviews, the full test suite and the walk.

**Counts:** high 0, medium 2, low 3, info 1. 52 of 52 claims held. bandit and pip-audit are clean.

## Fixed in 0.101.0

- **BUG-001 (medium):** the budget's Keep today's amount box took a row lock outside a transaction, a server error in production (tests hid it). `set_keep_current` now runs in one transaction. Test `test_the_box_takes_its_row_lock_in_its_own_transaction`.
- **EXP-001 (medium):** an ARC reviewer's Send by mail could show the print-and-mail service's refusal, which can quote the applicant's mailing address. The reviewer now reads only that the board or manager sends it; the full reason stays on the mailing in Paper mail. Test `test_a_reviewer_never_reads_the_services_reason_which_can_quote_an_address`.
- **BUG-002 (low):** the reviewer's Send by mail checked the service without the enclosure, so a text-only service (DocuPost) left the letter in Paper mail and blocked a retry. Both checks now ask for a service that carries the letter. Test `test_a_reviewer_needs_a_service_that_takes_the_letter_as_an_enclosure`.
- **EXP-002 (low):** the reviewer's "never twice" check and the send were not one step, so a double press could mail two letters. They now run under one lock per document. Test `test_a_reviewers_check_and_send_run_under_one_lock`.
- **BUG-003 (low):** pressing Send by mail again on Invitations mailed every owner without email a second paid letter. An owner mailed in the last 30 days is skipped and counted. Test `test_the_email_request_letters_are_not_mailed_twice_in_a_month`.

## Accepted (info)

- **SEC-001 (info):** `core.policy.granted_for` lets a board member whom the board narrowed out of `mail.print` or `invoice.enter` (D170) still mail an ARC decision letter and enter its postage invoice, through `arc.letter_mail` (itself subject to the narrowing). By design (owner 2026-12-12: ARC letters can be sent by every method by whoever decides them); the invoice still needs the usual approval. Recorded in docs/claude/roadmap.md.
