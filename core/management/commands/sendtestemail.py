"""Django's ``sendtestemail`` through the chosen service only: the guided
scripts (infra/poc/test-email.sh) use it to prove new keys, and Amazon SES's
backup must not make broken ones look right (D-EMAIL-BACKUP)."""

from django.core.management.commands import sendtestemail

from comms import email_backup


class Command(sendtestemail.Command):
    def handle(self, *args, **options):
        with email_backup.chosen_only():
            return super().handle(*args, **options)
