# Security review: release 0.118.0 (`v0.113.0..claude/project-thread-d0s936`)

Release 0.118.0 (owner 2026-12-16): fixes for the Aikido AI scan's verified logic findings (plan: project files aikido-triage/0118-plan.md). Three independent read-only reviewers (bugs; security claims; exposure of new code and deployment) on `git diff 7800aab..HEAD`. All 52 claims held. bandit: 0 issues; pip-audit: 0 vulnerabilities.

**Counts:** high 0, medium 4, low 4, info 3.

## Fixed in 0.118.0

- **BUG-001 / EXP-003 (medium, low):** releasing a held mailing for a sold home treated anyone who isn't an owner today as sold, so a letter meant for a former owner was dropped, a combined mailing was remade, and a failed send left an orphan copy. Now a group counts as sold only when its people owned the home when the mailing was made and don't now; a combined mailing for a sold home is released as made; the remake and its queueing are one savepoint. Tests `test_a_held_letter_to_a_former_owner_is_released_as_made`, `test_a_held_combined_mailing_for_a_sold_home_is_not_remade`.
- **BUG-002 (medium):** "Approve at the next meeting" opened on any later meeting. Only a later board or executive meeting that has been held or run live opens it. Test in `test_live_meeting_090.py` (an annual meeting doesn't open it).
- **BUG-003 (medium):** the draft minutes filed for the next meeting, their executive part and the executive session minutes filed on publication carry the whole text, and a recused member could read them in the library. Each board-only minutes document is withheld from the members recused from one of that meeting's items when filed (`governance.MinutesWithheld`, append-only; the library leaves them out by subquery). Test `test_the_draft_minutes_filed_in_the_library_are_withheld_from_a_recused_member`.
- **BUG-004 (low):** a paragraph beginning "General" or "Action items" ended the hiding of a recused member's item. Only exact section lines end it. Test `test_a_general_paragraph_after_a_withheld_item_stays_hidden`.
- **BUG-005 (low):** "Also send official notices here" for a phone-code login dead-ended on the fresh check; it now asks for the check and comes back. Test `test_notices_for_a_phone_code_login_ask_it_to_confirm_first`.
- **EXP-001 (medium):** a release tag moved on GitHub makes `git fetch --tags` fail ("would clobber existing tag"), so the update reported GitHub unreachable and never reached the moved-tag stop. The update and the agent read the refused fetch (`lib.sh clobbered_tag`, without `--quiet`, which hides git's line): exit 13 tag-moved, and System status names the moved release. Test `test_a_tag_moved_on_github_is_read_from_the_refused_fetch` (real repositories).
- **EXP-002 (low):** a phone code check Twilio refused didn't count toward the 5 wrong codes. It now counts; an outage or a missing setup never does. Test `test_checks_twilio_refused_count_toward_the_limit_but_an_outage_does_not`.
- **SEC-001 (info):** the CHANGELOG line on reversals and credits now says what changed (the D170 fallback; own-home refusal unchanged).

## Accepted

- The phone check holds the person's and the address's locks across the Twilio call: one check at a time each, by design (Aikido #63).
- EXP-004 (info): no change needed.

## Queued

- **BUG-006 (info):** a written consent opened before a member became a party to its item can no longer reach its signatures (roadmap.md).

## Readiness

- Whole suite on Bruce (run 49726452397, merged with 0.114): 26,171 passed; 2 failed on test text for the agent's fetch (fixed). Walk: live_meeting step 10 (known lane timing) and `/finance/accounting/chart/` phone "Name" cut off, which main's nightly walk on 0.114 also fails (not this release's).
