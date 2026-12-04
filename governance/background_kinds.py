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


@background.register(
    "governance.letter_draft",
    label="Writing the draft with AI",
    permission="letter.manage",
    waiting_for="Gemini",
)
def letter_draft(run, progress):
    from governance import presidents_letter as service
    from governance.models import PresidentsLetter

    letter = PresidentsLetter.objects.filter(pk=run.params.get("letter_id")).first()
    if letter is None:
        raise background.RunError("The letter is no longer there.")
    progress.waiting("Gemini")
    try:
        result = service.draft(
            letter,
            tone=run.params.get("tone", ""),
            length_words=int(run.params.get("length_words") or 0),
            notes=run.params.get("notes", ""),
            use_ai=True,
            actor=run.requested_by,
        )
    except service.LetterError as exc:
        raise background.RunError(str(exc)) from exc
    if result["source"] == "ai":
        return "Draft written with AI from the facts sheet. Check it below."
    if result["fallback"]:
        return f"{result['fallback']} The draft was written from the facts sheet instead."
    return "Draft written from the facts sheet."
