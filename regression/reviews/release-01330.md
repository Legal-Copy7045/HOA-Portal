# Security review: release 0.133.0 (`v0.132.0..claude/project-thread-9wqtn2`)

Release 0.133.0 (owner 2026-12-17): meetings made easier to run (folded PR 221, D-ONE-AGENDA: one agenda with private items E1, E2 at the end, standard Call to order and previous-minutes items, the chair's Next button and executive-session offer, votes at the noticed time, open live page is enough to vote). The branch had its own review (`meetings-one-agenda-20261218.md`) and an early Aikido pass. Three fresh, read-only reviewers (bugs, claims, exposure), full audit (52 claims), plus Aikido's PR 223 round. bandit clean.

**Counts:** high 0, medium 1 (fixed), low 5 (all fixed). Claims: 52 of 52 held. Aikido PR 223: 7 medium (3 in round 1, 4 in round 2), all fixed.

## Fixed

- EXP-001 (medium): one board member could publish a live meeting's minutes to every owner by recording everyone's votes on the new item 2 (Approve the minutes) with Record the board's votes, skipping rule `live.minutes_publish` (each member on their own device, fresh check). Minutes written at a live meeting are now approved only by the board's live vote (`minutes_item.recorded_votes_refusal` in `agenda.record_meeting_votes`; `_adopted` refuses a decision with no vote cast on a device). Test `test_recorded_votes_never_publish_minutes_written_at_a_live_meeting`.
- EXP-002 (low): minutes assembled after the meeting ended decided open or private from the item's flag now, so a tabled private item made public later went into the open minutes with its executive notes. `agenda.numbered` rows carry the privacy the meeting ended with and `assemble_texts` reads it. Test `test_a_tabled_private_item_made_public_before_assembly_stays_in_the_private_minutes`.
- EXP-003 (low): the meeting workspace listed private agenda rows to a meeting-tools user without `agenda.view`. Now only with it. Test `test_the_workspace_lists_no_agenda_rows_without_the_agenda_permission`.
- BUG-001 (low): an open minutes item left on a canceled meeting kept item 2 off every later agenda. The next new board meeting takes it over as its item 2. Test `test_minutes_left_on_a_canceled_meeting_move_to_the_next_one`.
- BUG-002 (low): the minutes item could be sent by written consent and then never apply. Refused. Test `test_the_previous_minutes_are_never_sent_by_written_consent`.
- BUG-003 (low): the owner packet said the draft minutes were in it; owner packets carry approved minutes only. Owners now read that the board approves them at this meeting. Test `test_the_owner_packet_never_points_to_draft_minutes`.

## Aikido (PR 223), 3 medium, fixed in one push

- A motion typed to begin with "Send this question to an owner vote:" read as sent to owners when none was. `live_meeting.open_vote` refuses it unless it comes from Put to an owner vote. Test `test_a_typed_motion_cannot_pose_as_an_owner_vote`.
- Typed agenda lines that merely mention minutes or call to order (for example "Approve minutes retention policy") were dropped. Only a line that is a standard item is left out (`minutes_item._is_call_to_order`, `_is_minutes_line`, whole-line match). Test `test_only_standard_lines_are_left_out_of_the_typed_agenda`.
- Rebuilding an ended meeting's packet split sections and recused copies by the item's current flag and meeting, so a tabled private item made public later went into the open board packet and the auditor copy, and the recused member lost their copy. Sections, recused members and the auditor-copy check now read the agenda the meeting ended with. Test `test_a_rebuilt_packet_keeps_a_tabled_private_item_sealed`.

## Aikido (PR 223), round 2: 4 medium, fixed

- An ended meeting's frozen agenda brought back a tabled item withdrawn since (packets rebuilt from it could show it). Withdrawn items are left out. Test `test_a_tabled_item_withdrawn_later_leaves_the_ended_meetings_agenda`.
- A minutes item whose vote was open when its meeting was canceled stayed there in Voting and kept item 2 off later agendas; moving it (Aikido's suggestion) would have left two ways to approve the same minutes (Aikido's next comment). Instead a meeting with a vote open at its live page can't be canceled until the vote is closed. Test `test_a_meeting_with_an_open_vote_cannot_be_canceled`.

- Record the board's votes (and a written consent) could still store a motion that begins with the owner-vote words, so the result and minutes would say it was sent to owners. `agenda.refuse_owner_vote_words` now guards every place a motion is stored (`open_vote`, `record_meeting_votes`, `send`). Test `test_recorded_votes_and_sent_motions_cannot_pose_as_an_owner_vote`.

## Queued for the catch-up release

- BUG-006 from the branch review: the previous-minutes item points to the meeting that was previous when it was created.
