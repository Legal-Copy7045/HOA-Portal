# Security review: release 0.212.0 (`da6ce187a...claude/project-thread-vrllhh`)

Reminders go only while they are still needed (D-STILL-NEEDED): one list of every reminder in `core/reminders.py`, each with a check asked right before it is sent, again after the commit, and again when a digest, a retried board notice or the message hold sends it. One migration (comms 0078, a text column on three tables). No permission, sign-in rule, address or dependency changed. No new approval.

Rounds on 2026-12-27, scoped to this release's own changes. Three independent read-only reviewers (bugs, security claims, exposure) read the first version. After those fixes and the outside review's, two fresh readers (design and line by line) read `65349796`, and a third read the fixes at `0dd948b1`; the changes after that touch only what it named.

**Counts:** critical 0, high 0, medium 3, low 12, info 2. SIR-001 and SIR-503 are one fault, found by both readers, and so are BUG-003 and SEC-002.

## Fixed in 0.212.0

- **BUG-001 (medium):** the check for a volunteer turn read it without access, failed, and so always let the reminder go.
- **SEC-001 (medium):** the masked copy of the database had no entry for the new columns.
- **SIR-501 (medium):** the day-before reminder of an event waited for the weekly summary, which would now drop it. It goes at once. **SIR-502 (low):** the same for volunteer turns.
- **BUG-002 to BUG-004, SEC-002, SEC-003, EXP-001 (low):** renewals already settled, held reminders checked for the person who gets them, the count of vote reminders, a failed check always sends, a draft request asks no neighbor.
- **SIR-001, SIR-503, SIR-504 (low), SIR-505 (info):** phone alerts the message hold kept are checked too, nobody is recorded as silent on a request decided a moment ago, the rule's wording.
- **SIR-702 (low), SIR-703 (info):** that recheck locks the request and works the deadline out again; wording.
- The outside review's points: phone alerts carry the check, a neighbor's reminder belongs to its round, addresses shared by two people, the board digest's short notice, the automatic ask when a home is added.

## Left

- **SIR-701 (low):** a phone alert queued just before the message hold is switched on is kept without its check.
- **Low:** a combined email about several deadlines or renewals names all of them although some are done since; a weekly summary the message hold already keeps is not read again line by line; a neighbor who gets the weekly summary hears of an acknowledgment only there; a volunteer notice that turns out not to be needed, or a refund reminder skipped while the bank still has the refund, is not sent later.
