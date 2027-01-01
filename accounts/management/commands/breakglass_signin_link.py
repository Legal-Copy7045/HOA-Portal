"""Break-glass: a one-time sign-in link for a login that lost every sign-in method,
when the board cannot run an assisted reset (owner 2026-12-21: sign-up is
passwordless for everyone, the first sysadmin too, so this must not need email).

    python manage.py breakglass_signin_link --email you@example.org \
        --actor you@example.org --reason "lost my only passkey after install"

Same gate as breakglass_enrollment_code: only while fewer than two *other* board
members have a passkey or app (otherwise the two-board-member assisted reset is
the way, D5). Those two may have lost their passkeys too, or be out of reach, and the
portal cannot tell: ``--board-locked-out`` says so and goes ahead (owner 2026-12-22,
D-EMERGENCY-SHEET); the audit record and the board's email say that it was used.

Removes the login's passkeys, apps, recovery codes and phone codes, prints a link that
works once within an hour (accounts.console_link), emails the person and the board, and
is audited.
"""

from allauth.mfa.models import Authenticator
from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction

from accounts import console_link
from accounts.mfa_reset import resetters
from accounts.models import User
from community.models import BoardSeat
from community.services import person_and_homes
from core.breakglass import BreakGlassCommand
from core.scoping import system_access


def board_can_reset(subject: User) -> bool:
    """Two other board members, none in the same household, can sign in with a passkey or
    app (D5)."""
    with system_access("break-glass sign-in link"):
        seated = (
            BoardSeat.objects.active()
            .exclude(person__user=subject)
            .values_list("person__user_id", flat=True)
        )
        enrolled = User.objects.filter(
            pk__in=Authenticator.objects.filter(
                user_id__in=[u for u in seated if u],
                type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN],
            ).values("user_id")
        )
        return len(resetters(subject, enrolled)) >= 2


class Command(BreakGlassCommand):
    help = "Break-glass: one-time sign-in link when no two other board members can reset."
    command_name = "breakglass_signin_link"

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("--email", required=True, help="The login's email address.")
        parser.add_argument(
            "--board-locked-out",
            action="store_true",
            help="The other board members can't sign in or be reached either: go ahead without "
            "them. Logged, and the whole board is emailed.",
        )

    def handle(self, *args, **opts):
        actor = self.resolve_actor(opts)
        with system_access("break-glass sign-in link"):
            subject = User.objects.filter(email__iexact=opts["email"].strip()).first()
        if subject is None:
            raise CommandError("No login has that email address.")
        skipped = board_can_reset(subject)
        if skipped and not opts["board_locked_out"]:
            raise CommandError(
                "Two other board members can sign in: use the assisted reset in the portal. If "
                "they can't sign in or be reached either, run this again with --board-locked-out "
                "at the end (logged, and the whole board is emailed)."
            )
        # Who ran it is recorded with the reset itself, and the link is shown before the
        # emails go (on commit): slow or broken email never hides either.
        with transaction.atomic():
            try:
                path = console_link.issue(
                    subject.email, board_skipped=skipped, named=person_and_homes(actor)[0]
                )
            except console_link.ConsoleLinkError as exc:
                raise CommandError(str(exc)) from exc
            self.audit(actor, opts, subject.pk)
            self.stdout.write(
                "Open this link to sign in once and add a new passkey or app (works once, within "
                f"an hour). Do not share it:\n\n  {settings.PORTAL_BASE_URL}{path}\n"
            )
            if skipped:
                self.stdout.write(
                    "The whole board is being emailed that this was done without them. Tell them "
                    "yourself too: the emails may not arrive.\n"
                )
            self.stdout.flush()
