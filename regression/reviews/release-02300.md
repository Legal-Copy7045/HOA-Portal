# Security review: release 0.230.0 (`main...claude/project-thread-dh8f0j`)

The Claude connector: connections last 30 days (7 days without a question ends one sooner) and their member renews them with a fresh passkey or authenticator check, with one reminder in the last 5 days; one board member turns the feature on (approval rule `connector.turn_on` removed, the owner's decision); the inspections tool works; an ended connection says so to the holder of its token. Also the photo step's ring and the count of features on. Migration accounts 0028. No anonymous page added, no dependency changed.

Two fresh read-only reviewers (design and security; line-level logic) read the release on 2026-12-29 (UTC). **Counts, first round:** critical 0, high 0, medium 1, low 8. All are fixed.

## Fixed

- **Renewal:** it is in the list of fresh checks. The page, the email and My items say that 7 days without a question still ends a connection.
- **Update:** a connection that had already ended by the old 24-hour rule stays ended; only one in use gets the 30 days.
- **Ended connections:** the words fit the reason: a replaced client ID, a seat that ended, or time.
- **Turning on:** the setup guide and an old request take their locks in the same order, so neither can stop the other.
- **Texts and checks:** the manual says when a connection ends, and every new test and manual check has its ID.

## Checked

Renewing changes no token, never brings an ended connection back, is refused during the lock after an account recovery and works only on the member's own connection. The connection still ends at once with the seat, a new password, a lost second factor, signing out everywhere or the feature switched off. The audit log has ids and dates only.
