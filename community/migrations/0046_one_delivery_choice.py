"""One delivery choice per person (0.86.0, owner 2026-12-08: "One setting for
communications, if they select email, they get email for everything").

The separate statement choices (``statement_emails``, D42; ``statement_paper``,
0.55) fold into the notices choice (``electronic_notice_consent`` with
``consent_changed_at``, D44), which now covers notices, statements and every
other owner communication. Each person's single choice, decided safely:

* chose paper for either (the paper statement as well as the email, or no
  statement email while getting their notices by mail, so the statement came
  on paper): mail for everything;
* chose email for notices and only unticked the statement email (no paper
  either): email, as they chose for notices;
* answered mail for notices but kept the statement email: mail for everything
  (paper wins where the two disagree);
* not an owner on the deed today (a household member or view-only contact)
  who unticked the statement email: answered "mail", which for someone who
  gets no paper means no statement email;
* not an owner today who answered mail long ago but kept the statement email:
  the old answer is cleared (never chosen), so the statement email continues;
  should they own a home again, notices go by mail until they answer (D44);
* everyone else: unchanged. Never answered stays never answered: notices go
  by mail until they agree (D44) and the statement email still reaches a
  login (D42's default).

Nobody is moved from mail to email: email is only ever kept where the person
agreed to it. Ids only; nothing is logged.

Also (owner 2026-12-08): ``ContactProfile.delivery_reset_at`` (a choice made
before owning a home is reset on becoming an owner), ``mail_lot`` ("Same as
my home's address" for one of several homes) and
``AccountChangeRequest.name_looks_different`` (a rename that reads as another
person, shown to the board).
"""

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q
from django.utils import timezone


def decide(*, consent, answered, statement_emails, statement_paper, owner):
    """What happens to one person's choice: "post" (answered mail), "clear"
    (back to never answered) or None (unchanged). Pure, so it is tested
    directly (community/tests/test_delivery_choice.py)."""
    if statement_paper:
        post = True
    elif not statement_emails:
        post = not consent
    else:
        if not owner and answered and not consent:
            return "clear"
        post = False  # mail for notices already stays mail
    if post and (consent or not answered):
        return "post"
    return None


def fold(apps, schema_editor):
    ContactProfile = apps.get_model("community", "ContactProfile")
    Ownership = apps.get_model("community", "Ownership")
    today = timezone.localdate()
    owners = set(
        Ownership.objects.filter(start_date__lte=today)
        .filter(Q(end_date__isnull=True) | Q(end_date__gt=today))
        .values_list("person_id", flat=True)
    )
    now = timezone.now()
    for profile in ContactProfile.objects.all().iterator():
        change = decide(
            consent=profile.electronic_notice_consent,
            answered=profile.consent_changed_at is not None,
            statement_emails=profile.statement_emails,
            statement_paper=profile.statement_paper,
            owner=profile.person_id in owners,
        )
        if change == "post":
            profile.electronic_notice_consent = False
            profile.consent_changed_at = profile.consent_changed_at or now
            profile.save(update_fields=["electronic_notice_consent", "consent_changed_at"])
        elif change == "clear":
            profile.consent_changed_at = None
            profile.save(update_fields=["consent_changed_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0045_welcome_letter_kind"),
    ]

    operations = [
        migrations.RunPython(fold, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="contactprofile",
            name="statement_emails",
        ),
        migrations.RemoveField(
            model_name="contactprofile",
            name="statement_paper",
        ),
        migrations.RemoveField(
            model_name="historicalcontactprofile",
            name="statement_emails",
        ),
        migrations.RemoveField(
            model_name="historicalcontactprofile",
            name="statement_paper",
        ),
        migrations.AddField(
            model_name="contactprofile",
            name="mail_lot",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="community.lot",
            ),
        ),
        migrations.AddField(
            model_name="historicalcontactprofile",
            name="mail_lot",
            field=models.ForeignKey(
                blank=True,
                db_constraint=False,
                null=True,
                on_delete=django.db.models.deletion.DO_NOTHING,
                related_name="+",
                to="community.lot",
            ),
        ),
        migrations.AlterField(
            model_name="contactprofile",
            name="electronic_notice_consent",
            field=models.BooleanField(
                default=False,
                help_text="The one delivery choice (0.86.0): notices, statements and letters by email.",
            ),
        ),
        migrations.AlterField(
            model_name="historicalcontactprofile",
            name="electronic_notice_consent",
            field=models.BooleanField(
                default=False,
                help_text="The one delivery choice (0.86.0): notices, statements and letters by email.",
            ),
        ),
        migrations.AddField(
            model_name="accountchangerequest",
            name="name_looks_different",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="contactprofile",
            name="delivery_reset_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="historicalcontactprofile",
            name="delivery_reset_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
