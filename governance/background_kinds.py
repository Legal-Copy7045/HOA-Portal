"""Governance work that runs on the worker with a progress panel
(core/background.py, owner 2026-12-04)."""

from __future__ import annotations

from core import background


@background.register(
    "governance.letter_draft",
    label="Writing the draft with AI",
    permission="letter.manage",
    waiting_for="Gemini",
)
def letter_draft(run, progress):
    from governance import presidents_letter as service
    from governance.models import PresidentsLetter

    letter = (
        PresidentsLetter.objects.unscoped("letter draft: board letters")
        .filter(pk=run.params.get("letter_id"))
        .first()
    )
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
