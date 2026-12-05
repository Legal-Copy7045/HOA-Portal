# 0.77.1 security review and bug review: how many on "I'll bring something else"

Diff-scoped review, 2026-12-05 (coordinator, Opus). Files: comms/social.py (add_bring_item, change_bring_item, _check_quantity), comms/bring_views.py (BringForm), comms/event_pdf.py (extras row), templates/comms/event_detail.html (extras row and its Change form).

- Authorization: unchanged. Adding still goes through `add_bring_item` (visible event, read-only refusal, self or committee-for-others rule, open list); changing through `line_for_user` and `can_change_line` (another person's line is 404, tested). No new page or URL.
- Input: how many is an integer 1 to 999, checked by the form and again in the service (`_check_quantity`), so a direct service call cannot store 0 or a huge number; the column is a PositiveSmallIntegerField. Missing means 1, so older clients keep working.
- Output: the item is auto-escaped as before; the times sign is an HTML entity; the audit metadata is unchanged (line id and field names, no personal data).
- Sign-up sheet items are unchanged: their quantity still checks against what is left (`_open_want`).

Findings: none.
