# Security review: release 0.141.0 (`v0.140.0..claude/project-thread-1x4t3s`)

Release 0.141.0 folds amendment voting: amendment ballots (PR 232, governance 0052), paper ballots with the QR photo page and the independent teller (PR 239, governance 0053, comms 0057, documents 0020) and recording with the documents as amended (PR 245, governance 0054). Three fresh reviewers (bugs, claims, exposure); bandit clean; claims CLM-004 to CLM-052 held, CLM-001 to CLM-003 restored by the fixes below.

**Counts:** high 0, medium 2 (fixed), low 7 (fixed), info 1 (fixed).

## Fixed

- BUG-001 (medium): the dashboard's "votes passed" line counted amendment questions once they closed, before the teller certified (and ignored a move's second majority). Amendment questions are left out. Test `test_the_dashboard_never_counts_amendments_passed_before_the_teller`.
- SEC-001 (medium): `AmendmentPaperCheck` (signer) was not scoped (D-SEC002). It is a scoped append-only model through its scan's home; `AmendmentBallot` (the teller, a board-wide choice shown to voters) is listed in NOT_OWNED with its reason. Test `test_a_paper_check_is_scoped_to_its_home` and the every-model guard.
- SEC-002 (low): casting for another home's lot told whether that home's paper ballot waited. The lot must be one of the voter's own first. Test `test_cast_says_nothing_about_another_homes_paper_ballot`.
- BUG-002 (low): a mailed ballot was dated when the teller added it. The teller may enter when it arrived (after the ballot opened, never in the future; audited `dated_by_teller`). Tests `test_a_mailed_ballot_that_arrived_in_time_counts_when_added_later`, `test_a_mailed_ballot_is_never_dated_in_the_future_or_before_opening`.
- BUG-003 (low): the reminder looked at question 1 only. It now goes to homes with any unanswered question and no paper ballot waiting, worded "has not voted on every amendment yet". Test `test_the_reminder_goes_to_homes_with_an_unanswered_amendment_only`.
- EXP-001 (low): the photo page's rate limiter lacked the vendor form's advisory lock (L-2). Added.
- EXP-002 (low): the recorded copy (exhibit of every home's record owners) was filed for all owners, past "Hide my details". Owner card 03:20 UTC 2026-12-19, "Board only for the stamped copy": filed board, manager and auditor only; owners read the as-amended pages.
- EXP-003 (low): `DatabaseCache.incr` resets a bucket to the 5-minute default timeout; both public pages now keep the hour (`cache.touch`).
- EXP-004 (info): the photo page docstring overstated which steps are rate limited; corrected.
- SEC-003 (low): the photo page exception is now in CLAUDE.md, docs/claude/security.md and CLM-001.

## Noted

- A teller-dated mailed ballot is still checked in the order of its arrival time; a home's earlier online ballot is kept, as the first-received rule says.
