# Security review: release 0.184.0 (`v0.183.1..claude/project-thread-qophu0`)

Release 0.184.0 is service top-ups (how each outside service is paid, bank lines of prepaid services booked by an approved rule, PostGrid's bills by their dates) and the emergency sheet's typed-in lines.

The first review ran on 2026-12-24 on the change against the prepared 0.183.1. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The record is `regression/reviews/stand-in/claude-project-thread-qophu0.json`.

A second round ran on 2026-12-25 on the release rebuilt on 0.183.1: two fresh reviewers side by side (design and claims; line-level logic), then a third on the fixes of their points.

**Counts, first round:** critical 0, high 0, medium 4 (each found by two reviewers), the rest low or info. 17 of the 18 claims this change can affect held; the last (no password or code on the emergency sheet) holds since the fix of SEC-001.

**Counts, second round:** critical 0, high 0, medium 1, low 10, info 2 (one point was found by two reviewers). 14 of the 15 claims checked held; CLM-053 now says that no check knows every way of writing a password.

## Fixed in this release

- **BUG-001, SIR-501 (medium):** a bank line paying a service's older invoice, already recorded as paid, could be booked again as a top-up.
- **BUG-002, SIR-503 (medium):** PostGrid's first month the association pays was saved and never used.
- **BUG-003, SIR-502 (medium):** an earlier first month did not reach a service already switched on.
- **BUG-007, SIR-504 (medium):** a numbered PostGrid bill was refused when its month was entered before bills had dates.
- **SEC-001, SIR-515 (low):** recovery codes in groups of four, and "the code for the safe is ...", were accepted on the emergency sheet.
- **EXP-001, SIR-511 (low):** a board member whose disclosure names a vendor could end or decline that vendor's top-up rule.
- **EXP-002 (low), EXP-004 (info):** a very long line was checked before its length; dates at the end of the calendar gave an error page.
- The other low points: a retired expense line, overlapping rules, vendors with short names, costs counted twice, words after a send, typed values kept on a refused bill, and the masked test copy.
- **SIR-518, SIR-001 (medium):** a service's bills switched on later than the first month the association pays skipped the months in between.
- **SIR-519, SIR-601 (low):** two people answering how a service is paid and switching on its bills at the same moment could enter a month not owed.
- **SIR-002, SIR-520 (low):** more ways of writing a password are refused on the emergency sheet, and ordinary words starting with "sk" no longer are.
- **SIR-517, SIR-605 (low):** a top-up that wasn't booked by itself had no reason beside it; with Books switched off the page now says nothing is booked.
- **SIR-521, SIR-606 (info):** a manual check's last line and a decision's wording.

## Left for the catch-up releases (#643)

- **EXP-003 (info):** the first save of the emergency sheet's lines asks for no fresh sign-in check; every later one does.
- **Low:** the masked copy's general bank rules.
- **SIR-602 (low):** bills switched on again go back to the first month paid; a month entered by hand on a combined invoice may not be recognized. Each still waits for approval.
- **SIR-603, SIR-604 (low):** the password check refuses a few harmless lines and misses a few forms.

## Not reviewed

No real bank feed line, PostGrid bill or top-up was tried (MAN-1595).
