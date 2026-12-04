"""Governance work that runs on the worker with a progress panel
(core/background.py, owner 2026-12-04)."""

from __future__ import annotations

from core import background


@background.register(
    "governance.meeting_notice",
    label="Sending the meeting notice",
    permission="meeting.manage",
    waiting_for="the email service",
)
def meeting_notice(run, progress):
    from governance import services
    from governance.models import Meeting

    actor = run.requested_by
    meeting = Meeting.objects.filter(pk=run.params.get("meeting_id")).first()
    if meeting is None:
        raise background.RunError("The meeting is no longer there.")
    if meeting.notice_sent_at:
        return "The notice was already sent."
    try:
        result = services.send_notice(meeting, actor=actor, progress=progress, skip=run.done)
    except services.GovernanceError as exc:
        raise background.RunError(str(exc)) from exc
    words = [f"Notice emailed to {result['emailed']} owner(s)."]
    if result["paper"]:
        words.append(
            f"{len(result['paper'])} owner(s) have not consented to email notice and need "
            "a paper notice: use Prepare paper notices in the Notice panel."
        )
    if result["short_days"]:
        words.append(
            f"Notice is {result['short_days']} day(s) shorter than the governing rule requires."
        )
    deadline_id = run.params.get("deadline_id")
    if deadline_id:
        try:
            services.complete_notice_deadline(meeting, deadline_id, actor=actor)
            words.append("The deadline is marked done on Tasks and deadlines.")
        except services.GovernanceError as exc:
            words.append(str(exc))
    return " ".join(words)
