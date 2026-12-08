"""Owner 2026-12-08 (review 0.85.0 M2): only a home the committee or the board
put on an ARC request's acknowledgement list recuses its people.

``committee_added`` marks those rows. Existing rows are filled in from what is
recorded: a locked row (plan neighbors, board additions), one asked because of
the Affected homes card (staff only), or one whose creator is not the
request's applicant counts as the committee's; the rest were added by the
applicant and recuse nobody from now on."""

from django.db import migrations, models


def fill(apps, schema_editor):
    SignoffRequest = apps.get_model("arc", "SignoffRequest")
    Person = apps.get_model("community", "Person")
    rows = SignoffRequest.objects.filter(lot__isnull=False).values_list(
        "pk", "locked", "asked_as_affected", "created_by_id", "arc_request__applicant_id"
    )
    user_person = dict(Person.objects.filter(user__isnull=False).values_list("user_id", "pk"))
    ids = [
        pk
        for pk, locked, affected, creator, applicant in rows
        if locked or affected or user_person.get(creator) != applicant
    ]
    SignoffRequest.objects.filter(pk__in=ids).update(committee_added=True)


class Migration(migrations.Migration):
    dependencies = [
        ("arc", "0022_neighbor_import"),
        ("community", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="signoffrequest",
            name="committee_added",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
