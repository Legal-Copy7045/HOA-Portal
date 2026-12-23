# Security review: release 0.173.0 (`b831a53f..claude/project-thread-uex7rx`)

Release 0.173.0 sends emails and letters again when they failed and only to those who missed them, fixes what a vote is on once it opens, keeps an Annual Board Letter step from an old page from acting on someone else's change, carries files added or deleted during a file store move, and shuts the scan reader's programs out of the worker's keys. It also holds small vendor and Acorn fixes (#553).

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.172.3; the codebase before it was audited the same day. The stand-in review ran beside them in four rounds; the record is `regression/reviews/stand-in/claude-project-thread-uex7rx.json`.

**Counts:** critical 0, high 0, medium 5 different ones (all fixed), the rest low. All 22 claims the change touches held. bandit is clean, gitleaks finds nothing, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **BUG-001, SIR-001, SIR-502 (medium):** every form on the Annual Board Letter carries what its page showed, so an approval or a facts sheet from an old page is refused.
- **SIR-101, SIR-601 (medium):** after a refused Save, the page offers no approval of a text it doesn't show.
- **SIR-501 (medium):** a renamed project type's size and permit still count for a request made under the old name.
- **SIR-503 (medium):** an infected changed file keeps its audit record when the step is undone.
- **SIR-002, SIR-505 (medium):** a completion reminder kept by the message hold is made once, not daily.
- **BUG-002, SIR-508 (low):** pressing Save again never overwrites the other person's text.
- **BUG-003 (low):** a pay code keeps working when a household is recorded again more than once.
- **BUG-005, SIR-602 (low):** a motion can't be reworded after its vote, and the refusal says what can still be done.
- **SIR-003, SIR-506 (low):** neighbors reminded once and waiting to be asked again at the update start their second round.

## Left for a catch-up (#558)

- **SEC-001, BUG-006, EXP-002, SIR-004 (low):** a scan program taken over by a crafted PDF could still read the keys of a command the server's scripts run in the worker container at that moment. It needs a working exploit in Ghostscript or Tesseract and a file the board or manager put forward. A container of its own closes it. The release notes say so.
- **EXP-003 (low):** whoever added a vendor can mark the other board members as conflicted and then approve it alone. Each mark is in the audit log.
- **EXP-001 (low):** comparing two versions with very many equal lines can take close to a minute; only the board and the manager can.
- **BUG-004, SIR-504 (low):** a completion reminder that fails at one of two addresses is not tried again there.
- **SIR-121, SIR-621 (low):** paper minutes wait only for a member who approved them, for about six hours; then the failure is in the audit log.
- **SIR-507 (low):** files a failed move left in the bucket stay there.
