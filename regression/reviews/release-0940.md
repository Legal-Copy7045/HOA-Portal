# Security review: release 0.94.0 (`v0.93.0...claude/project-thread-i8q3e0`)

Release 0.94.0 is PR 119, the base operational calendar (D-BASECAL): one governance migration (0041, an append-only `BaseCalendarEntry`), the board-only permission `calendar.plan`, a new rule group and a page under Calendar.

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.94 is a new minor version).

**Counts:** high 0, medium 2, low 4. All 52 claims held. bandit and pip-audit are clean. Who can see and confirm held: only the board confirms (view and service), the manager reads and gets 403 on confirm, everyone else gets 404; the entry is append-only (model, trigger, grants); the audit records counts only; nothing is sent to owners.

## Fixed in 0.94.0

- **BUG-001 (medium):** moving the regular board meeting that adopts the budget past the deadline was accepted, and the budget moved to an earlier meeting with all its publications. Fix: the budget meeting is chosen by the proposed days, and whichever line adopts the budget is held to the deadline. Test `test_the_budget_meeting_stays_before_the_deadline_when_moved`.
- **BUG-002 (medium):** the annual notice and the budget publications were worked out from the rule's date even when an annual meeting was already scheduled, or a meeting had been moved and confirmed earlier. Fix: they follow the meeting that actually stands (the confirmed entry's meeting, or an annual meeting already in the fiscal year). Test `test_publications_follow_an_annual_meeting_already_scheduled`.
- **BUG-003 (low):** notice days above 60 gave a reversed window. Fix: held to § 5308(a)'s 10 to 60 days. Test `test_the_notice_window_is_held_to_sixty_days`.
- **EXP-001 (low):** a moved regular meeting could go to any future date, two could share a day, and a time with a zone offset lost its offset. Fix: every moved meeting stays inside the fiscal year, two can't share a day, and an offset is refused. Test `test_moved_meetings_stay_in_the_year_and_take_local_times`.

## Queued

- **BUG-004 (low):** a required meeting whose proposed day has passed can't be moved from this page (a board starting mid-year schedules the annual meeting on the Meetings page instead).
- **BUG-005 (low, not verified):** changing the budget-days or cadence rule after confirming can offer a second budget meeting.
