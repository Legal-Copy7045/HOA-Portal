# Security review: release 0.184.0 (`v0.183.1..claude/project-thread-qophu0`)

Release 0.184.0 is service top-ups (how each outside service is paid, bank lines of prepaid services booked by an approved rule, PostGrid's bills by their dates) and the emergency sheet's typed-in lines.

The first review ran on 2026-12-24 on the change against the prepared 0.183.1. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The record is `regression/reviews/stand-in/claude-project-thread-qophu0.json`.

**Counts:** critical 0, high 0, medium 4 (each found by two reviewers), the rest low or info. 17 of the 18 claims this change can affect held; the last (no password or code on the emergency sheet) holds since the fix of SEC-001.

## Fixed in this release

- **BUG-001, SIR-501 (medium):** a bank line paying a service's older invoice, already recorded as paid, could be booked again as a top-up.
- **BUG-002, SIR-503 (medium):** PostGrid's first month the association pays was saved and never used.
- **BUG-003, SIR-502 (medium):** an earlier first month did not reach a service already switched on.
- **BUG-007, SIR-504 (medium):** a numbered PostGrid bill was refused when its month was entered before bills had dates.
- **SEC-001, SIR-515 (low):** recovery codes in groups of four, and "the code for the safe is ...", were accepted on the emergency sheet.
- **EXP-001, SIR-511 (low):** a board member whose disclosure names a vendor could end or decline that vendor's top-up rule.
- **EXP-002 (low), EXP-004 (info):** a very long line was checked before its length; dates at the end of the calendar gave an error page.
- The other low points: a retired expense line, overlapping rules, vendors with short names, costs counted twice, words after a send, typed values kept on a refused bill, and the masked test copy.

## Left for the catch-up releases (#643)

- **EXP-003 (info):** the first save of the emergency sheet's lines asks for no fresh sign-in check; every later one does.
- **Low:** the masked copy's general bank rules, and one more way of writing a safe's combination.

## Not reviewed

No real bank feed line, PostGrid bill or top-up was tried (MAN-1595).
