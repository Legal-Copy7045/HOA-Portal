# Security review: the meetings branch (`v0.130.0..claude/project-thread-b873ez`, D-ONE-AGENDA)

The meetings usability changes (owner 2026-12-17): one agenda numbering (private items E1, E2 at the end, board only), standard items on new board meetings (Call to order; approve the previous minutes as item 2), the chair's Next button and executive-session offer, votes open at the noticed time, the open live page is enough to vote (automatic device check-in on the session's sign-in, Confirm it's you before the start otherwise), owner-vote sends worded as sent. Governance migrations 0050-0051. Builder's own diff-scoped review before handback; the release review follows when the coordinator gives it a version. Three fresh, read-only reviewers (bugs, claims, exposure). bandit clean; pip-audit clean.

**Counts:** high 0, medium 3 (two are the same finding: BUG-001 = SEC-001), low 9, info 2. All fixed except BUG-006 (low, queued). Claims: all hold except CLM-012 until BUG-001 was fixed.

## Findings

- BUG-001 / SEC-001 (medium, fixed): approving attached previous minutes by the meeting vote approved whatever version was current at the close, so a version published during the vote (manager or board) was recorded as approved. The vote now approves only the version attached when it opened (`minutes_item._voted_version`, passed as `version_id`; `approve_minutes` refuses a newer one, the item stays "Not yet applied"). Tests `test_attached_minutes_are_approved_as_voted_never_a_later_version`, `test_attached_minutes_unchanged_during_the_vote_are_approved`.
- EXP-001 (medium, fixed): a check-in after a fresh check lasted to the planned end + 1 h with no cap, so a meeting whose end was set days away kept a session able to vote for days. It now ends at most `CHECKIN_HOURS` (6) after the check; one on the session's sign-in still ends with the live window. Test `test_a_fresh_check_in_never_lasts_past_six_hours_from_the_check`.
- EXP-002 (low, fixed): the automatic check-in checked `agenda.decide` only; a board narrowing of `meeting.check_in` is now honored. Test `test_a_narrowed_check_in_permission_gives_no_automatic_check_in`.
- EXP-003 (low, fixed): a private item tabled and later made public showed on the ended meeting's owner agenda with its E label. An item that ended the meeting with an E label stays private there. Test `test_a_tabled_private_item_made_public_later_stays_off_this_meetings_owner_agenda`.
- SEC-002 / BUG-004 (low, fixed): `sign_in_covers` dropped 0.106.0 EXP-004's "still scheduled" check; restored. Test `test_a_held_or_canceled_meeting_is_never_covered_by_the_sign_in`.
- BUG-002 (low, fixed): the refusal after the minutes were edited during the vote said "vote on them again", which the board can't (the item is decided). It now points to approving the new text from the minutes page.
- BUG-003 (low, fixed): lock-order inversion between the automatic check-in (advisory, then row) and a vote (row, then advisory). Both now take only the live row's lock.
- BUG-005 (low, fixed): an owner vote on the minutes or a procedural item was refused only by the page; the service refuses it too. Test `test_minutes_and_procedural_items_never_go_to_an_owner_vote`.
- BUG-007 (low, fixed): the owners' publication numbered items itself; it now uses `agenda.numbered`. Test `test_the_published_minutes_use_the_agenda_numbers`.
- BUG-008 (info, fixed): Confirm it's you said "covered" when it was too early to last the meeting; it now says when to confirm again. Test `test_confirming_too_early_says_when_to_confirm_again`.
- BUG-009 (info, fixed): the automatic check-in looks again for one once it holds the lock (two overlapping requests from the same session can still each make one; harmless, the later token wins).
- BUG-006 (low, QUEUED for the catch-up release): the previous-minutes item points to the meeting that was previous when the meeting was created; inserting a special meeting between two scheduled ones leaves the later item on the older minutes (the board can withdraw it and approve from the Minutes step).

## Checked and held

No private title reaches owners, the manager's read-only view or the screen share (owners' agenda, present view, owner packets and .zip folders, open minutes, workspace). No new page or anonymous route; new live actions are chair- or member-only POSTs. Audit metadata carries ids and flags only. Append-only records are only inserted.

## Aikido (PR 221), early pass: 2 medium, 2 low (all fixed in one push)

- Tabled private items bypassed recusal in the old meeting's minutes (medium, fixed): `live_minutes.text_for` now reads the one agenda's rows (tabled items kept under their frozen numbers and privacy) and matches `E1.` headings; it found no own heading for E-labelled items before, so it showed nothing at all (failed closed). Test `test_a_recused_member_never_reads_their_own_tabled_private_item_in_the_minutes`.
- The previous-minutes item could be adopted before that meeting was held, then stuck (medium, fixed): the source is blocked until the meeting is held (or says it was canceled), and the live vote refuses any blocked source before it opens. Test `test_the_previous_minutes_cannot_be_voted_before_that_meeting_is_held`.
- Standard items' audit events lacked the web request (low, fixed): `create_meeting` passes its request. Test `test_standard_items_carry_the_web_requests_audit_trail`.
- A check-in made at the deadline could carry a vote after `expires_at` (low, fixed): `cast` refuses an expired check-in.
