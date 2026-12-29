"""Django's ``sendtestemail`` through the chosen service only: the guided
scripts (infra/poc/test-email.sh) use it to prove new keys, and Amazon SES's
backup must not make broken ones look right (D-EMAIL-BACKUP). An email the
portal held back (the message hold before launch) is a failure here: nothing
reached the mail service, so nothing was proved."""

from contextlib import contextmanager

from django.core.mail import EmailMessage
from django.core.management.base import CommandError
from django.core.management.commands import sendtestemail

from comms import email_backup


@contextmanager
def _counted():
    """What each ``EmailMessage.send`` returned: Django's own command drops it."""
    counts, original = [], EmailMessage.send

    def send(self, *args, **kwargs):
        went = original(self, *args, **kwargs)
        if self.recipients():  # Django's own first message has none with --admins alone
            counts.append(went)
        return went

    EmailMessage.send = send
    try:
        yield counts
    finally:
        EmailMessage.send = original


class Command(sendtestemail.Command):
    def handle(self, *args, **options):
        with email_backup.chosen_only(), _counted() as sent:
            result = super().handle(*args, **options)
        if 0 in sent:
            raise CommandError(
                "The portal held this email back, so nothing was sent and the mail settings "
                "were not tried. Before launch only board members' addresses get email."
            )
        return result
