# Security review: release 0.95.0 (`v0.94.0...claude/project-thread-i8q3e0`)

Release 0.95.0 is PR 125, the Act 115 of 2022 meeting rules (D-STATUTE-0.95): § 5308(d) meet-the-candidates session, § 5308(e) recording links, § 5306(a)(6)(ii) Bylaws amendment votes with an independent reviewer, § 5309(a)(2) quorum fallback; governance migration 0042 (renumbered from 0041 at integration, after 0.94.0's base calendar).

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.95 is a new minor version).

**Counts:** high 0, medium 2, low 7, info 2 (several found by two reviewers). All 52 claims held; bandit and pip-audit are clean. New routes are sign-in, POST-only with CSRF, scoped (404 out of scope) and in the URL matrix; recording links are https only; the six new tables are append-only; audit carries ids and counts only.

## Fixed in 0.95.0

- **BUG-001 (medium):** after a second failed quorum, the meeting page could say the notice stated the § 5756(b)(2) fallback when a notice drafted earlier went out without it. Fix: the sentence is promised only when no notice is drafted or sent yet, and the page says the notice "said so" only once it has gone out. Tests `test_a_drafted_notice_is_never_promised_the_fallback_sentence`, `test_two_failed_meetings_open_the_fallback`.
- **BUG-002 (medium):** the meet-the-candidates session's meeting could be cancelled by a candidate on the board, or after voting was set, so voting could open with no session held. Fix: a candidate in the election can't cancel it, and nobody can once voting is set. Test `test_the_session_and_an_open_amendment_vote_hold_their_meetings`.
- **BUG-005 (low):** a meeting holding an open Bylaws amendment vote could be cancelled under it. Fix: close the vote first. Same test.
- **BUG-004 (low):** a cancelled meeting could be recorded as a failed quorum. Fix: refused. Test `test_only_the_board_records_no_quorum_and_never_for_a_cancelled_meeting`.
- **EXP-001 / SEC-002 (low / info):** the manager could record that an owners' meeting had no quorum, which can turn on the quorum fallback; the decision gives it to the board. Fix: board only (`vote.manage` as well), and the form shows only to the board. Same test.
- **EXP-002 / SEC-001 (low):** the reviewer could be any person by id. Fix: only a current owner the page offers. **EXP-004 (info):** independence is re-checked when the reviewer certifies. Test `test_the_reviewer_must_still_be_independent_and_an_offered_owner`.
- **EXP-003 / BUG-003 (low):** one board member could record the reviewer's "signed paper certificate" with any count, locking the named reviewer out. Fix (recommended to the owner, decision pending): a board member records it only for a reviewer with no portal login; a reviewer with a login certifies themselves. Test `test_the_board_records_a_paper_certificate`.
