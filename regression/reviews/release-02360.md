# Security review: release 0.236.0 (`main...claude/project-thread-dh8f0j`)

The Claude connector reads what was sent and who changed what (`accounts/connector_activity.py`, D-CONNECTOR): `messages_sent` mirrors Sends and deliveries, `activity` the activity log. Read only. No migration, no new page, no dependency changed.

Two fresh read-only reviewers (security, asked to find who voted or answered; line-level logic) read the release twice on 2026-12-30 (UTC), the second time after the fixes of the first. **Counts:** critical 0, high 0, medium 9 different points, the rest low. All are fixed with tests or, where the promise was wider than needed, the promise was made exact, before anything was released.

## Fixed

- **Who voted (medium):** the email that tells co-owners their home has voted is sent by the voter, so its sender gave the home away. Such mail now names neither sender nor reader, and mail about a nomination or a vendor review the same.
- **A sysadmin's own ballot (medium):** every request of a sysadmin is a row with its page, the ballot page too. Rows about a page an owner votes, stands for the board or answers on tell nobody.
- **Too much hidden (medium):** who extended a vote or closed a survey is board work and is told; secrecy goes by action, and a test sorts every action, area and page the portal has.
- **Several people in one detail (medium):** they came back as nobody.
- **A board member asking for a topic as an owner (medium)** is not named, and a board member's name never stands beside a home.
- **The promise (medium):** neighbors' answers about a project and event sign-ups are told by lot number, like the rest of that board work, and the documents say so.
- **Searching:** "Lot 1" finds no Lot 12, and Claude's own look-ups come only when asked for.

The last fixes were tested but not read by a further pair.

## Accepted

- Which home got which subject, and what each home's login did and when, go to Anthropic when a board member asks.
- Text messages are on no page, so they are not read.

## Checked

Each tool asks for a board seat and its page's permission. What the page withholds from the reader (their own matter, a private agenda item) is withheld before anything is searched or counted. Searching a name finds nothing, whether it is known or not.
