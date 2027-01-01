# Security review: release 0.242.0

Thirteen small page fixes found by the full check of 0.239.0 (D-PAGES-0242, issue #862): a bank line starts with no category chosen, buttons show only to people who can use them, one count of settings that need attention, and clearer words. No migration, no dependency changed, no permission changed.

Four fresh read-only reviewers read the change on 2027-01-01 (UTC): the design, the logic, the fixes with security in mind, and the last changes. **Counts:** critical 0, high 0, medium 3, low 8, info 2 (the same finding from two reviewers counted once). All of it was found before the release and fixed, but for one test that could ask more.

## Fixed

- **False duplicate warnings (medium):** the new bill numbers ("Reimbursement claim #12", "#13") looked like a retyped invoice number. Two bills the portal made from claims are no longer compared that way; the same amount close together, and everything typed by a person, still is.
- **The helper's panel (medium):** it offered "Ask the board" to nobody, because the panel didn't know who was reading.
- **Missing guide note (medium):** the new catalogue page had no entry in the how-to map, which a test requires.
- **Smaller (low):** a former owner is not sent to an address that isn't shown; a category that is no longer offered is not named as the usual one, and still counts as a second one; a switched-off feature's setting says so instead of "Default"; Getting started, My account, the dashboard and Help no longer offer "Ask the board" to a view-only contact; an outdated scenario, and one sentence in the decisions.

## Checked

- The server refuses a bank line and a coding rule without a category. The hint about earlier lines shows only to people who can code them, and nothing is booked from it.
- Former owners read only the association's name and mailing address.
- Titles on a meeting notice's page are behind the same permission as the notice, which names them itself.
- The count of settings shows only on pages that already list them.
- Nothing new goes to the logs or the audit log. bandit and the other scans report nothing new.
