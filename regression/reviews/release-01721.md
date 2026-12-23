# Security review: release 0.172.1 (`6ae541b7..claude/project-thread-yk3u6g`)

Release 0.172.1 lets the board click where each signature goes on an uploaded PDF, and adds two types of volunteer activity: shifts on a set date, and help when needed. It also lets online services become vendors without insurance or a W-9 (D-VENDOR-NO-FORM), which was reviewed twice on its own branch: no critical or high, five medium, all closed there.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.172.0; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-yk3u6g.json`. Each part also had its own two-pass review when it was built.

**Counts (first round):** critical 0, high 0, medium 2, low 12, info 3 (several reported twice). All 53 claims held; those the change does not touch rest on the same day's earlier audits. bandit is clean; pip-audit reports nothing beyond the recorded exception.

**Limits:** the page for placing signatures was tested without a real phone (MAN-1491), and shifts and requests without real neighbors (MAN-1480).

## Fixed in this release

- **SIR-502 (medium):** someone who came to a full shift without signing up can be added once it started, and recorded.
- **SIR-501, BUG-001, SEC-003 (medium):** canceling a committee's event tells the people running its volunteer shifts, as canceling a board event did.
- **SIR-503, BUG-002 (low):** a place held by someone who can no longer volunteer is open to others; the email says when a place is still held by someone who can't come.
- **SIR-504 (low):** the backup list is asked only for a shift the person could sign up for.
- **SIR-505 (low):** those running a request can record anyone on its list.
- **EXP-002 (low):** joining a list of helpers does not open its closed requests from before.
- **SEC-001 (low):** an event that became private is not named to people who can't open it.
- **SEC-002 (low):** a helper who has not accepted the newest terms does not see other helpers' names on the record form.
- **EXP-001 (low):** the signing page names the page the signature goes on.
- **SIR-506, BUG-004, SEC-004, EXP-003 (info):** nothing is emailed about shifts while Volunteering is switched off.

## Left for a catch-up (#548)

- **BUG-003 (low, older):** a PDF of about 500 pages can be signed but not completed.
