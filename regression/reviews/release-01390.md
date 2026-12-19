# Security review: release 0.139.0 (`v0.138.0..claude/project-thread-ohr7gd`)

Release 0.139.0 folds SEC-002 scoping of the last 28 home and person records with phone-session option A (PR 237), Aikido catch-up follow-ups (PR 244), the go-live grace period holding every charge (PR 269), the receipt icon on each online payment line (PR 271), the pre-launch send with two board approvals (PR 272, comms 0055), the Gemini busy fallback chain (PR 273) and the fluffier Santa hat (PR 274). Three fresh reviewers (bugs, claims, exposure); bandit and pip-audit clean.

**Counts:** high 0, medium 2 (fixed), low 3 (2 fixed, 1 owner's choice).

## Fixed

- BUG-001 (medium): a pre-launch send's paper mailing came from `papermail.who_gets_paper()`, so every non-consenting owner it emailed also got a letter, and the preview's paper count disagreed with the mailing. The mailing now keeps only the people the pre-launch plan leaves on paper (`owner_comms._paper_only_for_plan`). Test `test_the_owners_moved_to_email_get_no_letter_as_well`.
- SEC-001 (medium, CLM-006): the pre-launch approval's fresh check (service and page) was not in `core.fresh_mfa.REGISTRY`; both are registered ("Approve a pre-launch send past the message hold").
- BUG-002 (low): a pre-launch send drafted while the hold was on could be approved after mail was opened and still skip owners' notice choices. Approval is refused once the hold is off. Test `test_it_is_refused_once_the_hold_is_off`.
- BUG-003 (low): with every charge held, the collections tracker counted dues posted today as past due (`go_live.held_cents` now needs `posted_on < today`). Test `test_a_charge_posted_today_is_not_counted_as_held_past_due`.

## Noted

- EXP-001 (low): a pre-launch send emails every owner with an address on file, consent or not, and mails only those with none. This is the owner's choice on 2026-12-18 ("Everyone with an email on file"); keep pre-launch sends to announcements, never statutory notices.
- Visibility narrowed (SEC-002, info): a sysadmin without `lot.view_all` sees the newly scoped records' audit details withheld.
