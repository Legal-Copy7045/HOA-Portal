# Security review: release 0.238.0 (`main...claude/project-thread-kji2wm`)

The account activation pages and the owner setup's Paying step: one privacy line instead of the Clarity notice (D-CLARITY-SIGNUP), the photo background and a shorter recovery codes page in the sign-in set-up, no "You're all set!" while something is left, and a Paying step that can't be passed by mistake (D-SETUP-PAY). No migration, no new page, no dependency changed.

Two fresh read-only reviewers (security; line-level logic) read the activation pages, then both halves joined, on 2026-12-30 (UTC). The three release reviewers (bugs, claims, exposure) then read the finished release on 2026-12-31. **Counts:** critical 0, high 0, medium 2, low 14, info 1 (some reported twice). All are fixed, but one low that was not real. Record of the first two rounds: `stand-in/claude-project-thread-kji2wm.json`.

## Fixed

- **A payment set-up while viewing as a demo persona (medium):** demo mode refuses the payment pages by their address, and the Paying step now starts the set-up from its own. The start itself refuses too.
- **Message boxes above the recovery codes (medium):** they still showed, because their templates don't know the page they appear on. The sign-in set-up now leaves them out where they are made.
- **Paying (low):** a bank account being verified is no longer offered a second set-up or told that nothing is set up; paused automatic payments say so. Set up pressed after automatic payments were switched off returns to the step with a message.
- **Text codes while viewing as a demo persona (low, older than this release):** the same gap as for payments, in the step before; closed in the text service itself.
- **Words for the home's payments (low):** a co-owner is no longer told the bank account is theirs, a paused yearly payer is told these options are monthly, and Clarity doesn't get the Skip question's words when payments are paused.
- **Release notes (info):** two sentences promised more than the pages do.
- **Practice runs (low):** they end as real use does, with and without automatic payments.
- **Words (low):** the recovery codes module described an audit record that printing no longer makes.

Two more readers then read the last fixes on 2026-12-31: three low points, fixed (the last page tells of paused automatic payments at any of an owner's homes, and the check line promises an address only when there is one).

## Accepted

- **Weaker recording notice:** the owner chose the single privacy line on 2026-12-30. Clarity still records these pages with typed values masked, and the privacy policy says so. Whether that is enough notice under Pennsylvania law stays an open question for the association's lawyer.

## Checked

Access to each changed page, form protection, redirects, where Clarity loads, what a practice run writes, and that recovery codes still need the owner's own fresh sign-in check.
