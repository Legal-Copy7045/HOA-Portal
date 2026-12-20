"""Work the background worker does for comms (core/background.py)."""

from __future__ import annotations

from core import background


@background.register(
    "comms.owner_communication",
    label="Sending an owner notice by email",
    permission="owner_comms.view",
    waiting_for="the email service",
)
def owner_communication(run, progress):
    """An approved owner notice's emails, one per owner with progress,
    resuming where a restart stopped (owner 2026-12-07). The paper letters
    were queued when it was approved."""
    from comms import owner_comms
    from comms.models import OwnerCommunication
    from core.scoping import system_access

    with system_access("owner communication run"):
        comm = OwnerCommunication.objects.filter(pk=run.params.get("communication_id")).first()
    if comm is None or owner_comms.release_of(comm) is None:
        raise background.RunError("This notice is not approved, or no longer there.")
    sent = owner_comms.deliver_emails(comm, progress=progress, skip=run.done)
    st = owner_comms.status(comm)
    words = f"Emailed {sent} owner(s)."
    if st.release.paper_letters:
        words += (
            f" {st.release.paper_letters} paper letter(s) are queued on Paper mail: print and "
            "mail them, or send them through the print-and-mail service, then mark them mailed."
        )
    from django.urls import reverse

    return words, reverse("owner_communication", args=[comm.pk])
