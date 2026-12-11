# Security review: release 0.93.0 (`v0.92.1...claude/project-thread-i8q3e0`)

Release 0.93.0 brings together PR 118 (insurance checks against the official text of 68 Pa.C.S. § 5312), PR 120 (no large empty layout gaps; the ARC vote form moves under the description) and PR 121 (who did something is shown by name, not email). There are no migrations, and no workflow, Dockerfile or deployment file changes.

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.93 is a new minor version).

**Counts:** high 0, medium 0, low 4, info 2. All 52 claims held (CLM-001 to CLM-052). bandit and pip-audit are clean. Before the release review, each feature had its own review: PR 118 lows fixed (a text-only reason kept when a deductible is recorded, a note that percentage deductibles are not counted); the lapse letter says "calls for" (owner's choice, until counsel confirms); PR 120's test gap closed (the applicant, a recused reviewer and the manager get no vote form).

No page or form shows to anyone new: the vote form is included only for `can_decide`/`can_decide_appeal`, as before, and every `|person_name` page is staff-only.

## Fixed in 0.93.0

- **BUG-001 (low):** the § 5312(a)(1) check took off the policy-level deductible of a package policy that carries no property coverage (a liability-only package), so a Met check could read "Confirm with your agent". Fix: a package's own deductible counts only when the package covers property. Test `test_a1_ignores_a_liability_only_packages_own_deductible`.
- **BUG-002 (low):** a refused or invalid vote, and the vote reminder email, pointed to `#decide`, which after PR 120 is the summary panel, not the form. Fix: both go to `#vote`; a recorded vote still returns to the decision panel. Test `test_an_invalid_vote_goes_back_to_the_vote_form`.
- **SEC-001 (low, found by the whole-codebase audit, older than this release):** the two-signature rule's citation was put unescaped into the Issue checks form's help text, which the field template prints as HTML, so a board member could put markup there (the CSP stops scripts). Fix: the citation is escaped. Test `test_the_check_form_shows_the_two_signature_citation_as_text`.

## Queued

- **EXP-001 (low):** audit and approval pages (Sysadmin activity and its CSV, server tasks, the key change "Confirm in person" warning) now name the person by display name, which is not unique. Two logins with the same name could look alike. The records hold the right login. Queued: add the role or a short login hint on audit and approval pages, with a test for two logins sharing a name.
- **EXP-002 and BUG-003 (info):** a login with no person record (for example one created on the server's command line) shows the part of its email before the @. Queued with EXP-001: show the given default, or "a portal login", instead.
