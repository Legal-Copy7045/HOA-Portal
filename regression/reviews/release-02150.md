# Security review: release 0.215.0 (`main...claude/project-thread-766mrd`)

What the second go-live rehearsal found (D-FIRST-CHARGE-WAITS, D-SHARED-INBOX). No migration, permission, sign-in rule, address or dependency changed. No new approval.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-27; two more fresh readers, one after the other, read the versions with those points fixed.

**Counts:** critical 0, high 0, medium 8, low 10, info 0. Several mediums are one fault, found by both reviewers.

## Fixed in 0.215.0

- **SIR-001, SIR-502 (medium):** the wait for the first portal charge date depended on the message hold, so opening mail would have started the charges. It no longer does.
- **SIR-002, SIR-501 (medium):** Owner accounts had no button to post a month by hand while automatic posting waits.
- **SIR-503, SIR-601 (medium):** a month posted by hand could make the daily check charge the current month too. Automatic posting now starts on the next 1st.
- **SIR-602 (medium):** a first charge date in a month already past left that month uncharged without a word. My items and Owner accounts now name it.
- **SIR-003, SIR-504 (medium):** reminders went to an address the owner can never sign up with.
- **SIR-505, SIR-507, SIR-508, SIR-603, SIR-604 (low):** a failed run hidden by the hold, and words on Invitations, My items and Owner accounts that no longer matched.

- **SIR-701 (medium, third round):** a month left out after an earlier one was posted by hand was never named. It now is.

## Left for catch-up (#822)

- **SIR-506 (low):** clearing the date still says that every home is charged on the next 1st.
- **SIR-702 (low):** only the last three months are looked at for one that was never charged.
- **SIR-703 (low):** with printed letters switched off, the hint about them doesn't show when the only owners it would help have an email that signs in to another account; two setting descriptions name only the older cases.
