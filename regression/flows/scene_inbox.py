"""Scene for the Inbox flow: an email from an owner, already read from the association's mailbox
(no mailbox is connected on the demo site, so the reader's row is made here, as
``comms.inbox_reader`` would after a checked delivery). The Inbox feature is on."""

from __future__ import annotations


def setup(scene) -> dict:
    from django.utils import timezone

    from comms.models import (
        InboundEmail,
        InboundEmailPerson,
        InboxAuth,
        InboxHold,
        InboxState,
    )
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    person = scene.person("owner2")
    n = (
        InboundEmail.objects.filter(
            subject__startswith="Standing water by my mailbox (walk)"
        ).count()
        + 1
    )
    subject = f"Standing water by my mailbox (walk) {n}"
    email = InboundEmail.objects.create(
        dedupe=f"walk-inbox-{n}",
        message_id=f"walk-inbox-{n}@mail.example.com",
        sender_address=scene.people["owner2"]["email"],
        sender_name=person.display_name,
        sender_hash=f"walk-inbox-{n}",
        to_address="board@oakcreek.example.com",
        subject=subject,
        text="Hello, after every rain there is standing water by my mailbox. Could someone look?",
        received_at=timezone.now(),
        auth=InboxAuth.CHECKED,
        state=InboxState.INBOX,
        hold=InboxHold.OTHER,
    )
    InboundEmailPerson.objects.create(email=email, person=person)
    return {"email_id": email.pk, "subject": subject}
