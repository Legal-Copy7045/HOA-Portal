"""Work the background worker does for comms (core/background.py)."""

from __future__ import annotations

from core import background


@background.register(
    "comms.owner_communication",
    label="Sending an owner notice by email",
    permission="owner_comms.view",
    waiting_for="the email service",
    for_portal=True,
)
def owner_communication(run, progress):
    """An approved owner notice's emails, one per owner with progress,
    resuming where a restart stopped (owner 2026-12-07). The paper letters
    were queued when it was approved."""
    from django.urls import reverse

    from comms import owner_comms
    from comms.models import OwnerCommunication
    from core.scoping import system_access
    from documents.mail_attachments import AttachmentError

    with system_access("owner communication run"):
        comm = OwnerCommunication.objects.filter(pk=run.params.get("communication_id")).first()
    if comm is None or owner_comms.release_of(comm) is None:
        raise background.RunError("This notice is not approved, or no longer there.")
    left = run.params.get("left")
    failed = list(run.params.get("failed") or [])
    passed = list(run.params.get("passed") or [])  # no longer get it by email
    # Taken down, corrected or canceled before their turn. Once recorded they stay "not
    # emailed", also when the server stopped then and the announcement was put back (#810).
    stopped: list[int] = list(run.params.get("stopped") or [])

    def note(person_id: int) -> None:  # saved at once: a restart never loses one
        failed.append(person_id)
        _keep(run, dealt_with=True, failed=failed)

    def pass_over(person_id: int) -> None:
        passed.append(person_id)
        _keep(run, dealt_with=True, passed=passed)

    why = "The email service did not take the email to"
    if not stopped:
        done = run.done
        try:
            owner_comms.deliver_emails(
                comm,
                progress=progress,
                skip=done,
                only=left,
                failed=note,
                passed=pass_over,
                stopped=stopped.extend,
            )
        except AttachmentError:  # read before the first email: nobody in this run got one
            why = "The attachment could not be read, so no email went to"
            people = owner_comms.email_people(comm)
            if left is not None:
                people = [p for p in people if p in set(left)]
            for person_id in people[done:]:
                note(person_id)
    if stopped or (failed and owner_comms.withdrawn(comm)):
        unsent = set(stopped) | set(failed)
        _keep(run, stopped=sorted(unsent))  # the notice's page says who did not get it
        sent = len(set(owner_comms.email_people(comm)) - unsent - set(passed))
        return (
            f"{owner_comms.over(comm) or 'It was taken down for a while'}: {sent} owner(s) had "
            f"been emailed, {len(unsent)} were not.",
            reverse("owner_communication", args=[comm.pk]),
        )
    if failed:
        waited = int(run.params.get("waited") or 0)
        if waited < len(owner_comms.EMAIL_RETRY_MINUTES):
            # With ``done`` at once: a restart here starts on the ones left.
            _keep(run, start_again=True, left=failed, failed=[], waited=waited + 1)
            raise background.TryLater(
                f"{why} {len(failed)} owner(s): the portal tries them again later.",
                minutes=owner_comms.EMAIL_RETRY_MINUTES[waited],
            )
        owner_comms.paper_instead(comm, failed)
    st = owner_comms.status(comm)
    others = set(failed) | set(passed)
    words = f"Emailed {len(set(owner_comms.email_people(comm)) - others)} owner(s)."
    if failed:
        words += f" {why} {len(set(failed))} owner(s)."
    if others:
        by_paper, by_nothing = owner_comms.reached_by_paper(comm, others)
        if by_paper:
            words += f" A paper copy for {by_paper} owner(s) is on Paper mail."
        if by_nothing:
            words += f" {by_nothing} got neither (no mailing address, or no longer an owner)."
    if st.release.paper_letters:
        words += (
            f" {st.release.paper_letters} paper letter(s) are queued on Paper mail: print and "
            "mail them, or send them through the print-and-mail service, then mark them mailed."
        )
    return words, reverse("owner_communication", args=[comm.pk])


def _keep(run, *, start_again: bool = False, dealt_with: bool = False, **params) -> None:
    """Save what is left of a run (ids and counts only) at once;
    ``start_again``: with its count of people done back at none;
    ``dealt_with``: counting the person just noted, so a restart goes on with
    the next one (catch-up #499)."""
    from core.models import BackgroundRun

    run.params = {**(run.params or {}), **params}
    fields = {"params": run.params}
    if start_again:
        run.done = fields["done"] = 0
    elif dealt_with:
        run.done = fields["done"] = (run.done or 0) + 1
    BackgroundRun.objects.filter(pk=run.pk).update(**fields)


@background.register(
    "comms.inbox_documents",
    label="Reading the email's documents",
    permission="inbox.act",
    waiting_for="Gemini",
)
def inbox_documents(run, progress):
    """ "Read it and suggest" on an Inbox email (D-EMAIL-DOC)."""
    from django.http import Http404
    from django.urls import reverse

    from comms import inbox_documents as documents
    from comms import inbox_ui

    try:
        email = inbox_ui.email_for(run.requested_by, run.params.get("email_id"))
    except Http404:
        raise background.RunError("This email is no longer there.") from None
    progress.waiting("Gemini")
    documents.read_email(email, actor=run.requested_by)
    return "Read. Check what the portal suggests.", reverse("inbox_email", args=[email.pk])
