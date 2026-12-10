# 0.89.0 review C-1: pin a resale certificate request to the selling owners' ownership
# account, so a certificate issued after the transfer never shows the buyer's account.
# Open requests (submitted, in progress) take the account that covered the day they were
# made; issued and canceled ones keep none (their certificates are already stored).

import django.db.models.deletion
from django.db import migrations, models


def pin_open_requests(apps, schema_editor):
    ResaleRequest = apps.get_model("ledger", "ResaleRequest")
    Account = apps.get_model("community", "Account")
    for req in ResaleRequest.objects.filter(state__in=["submitted", "in_progress"]):
        day = req.created_at.date()
        rows = list(
            Account.objects.filter(lot_id=req.lot_id)
            .order_by("opened_on", "id")
            .values_list("id", "opened_on", "closed_on")
        )
        covering = [
            pk for pk, opened, closed in rows if opened <= day and (closed is None or closed > day)
        ]
        later = [pk for pk, opened, _closed in rows if opened > day]
        pinned = covering[-1] if covering else (later[0] if later else None)
        if pinned is not None:
            ResaleRequest.objects.filter(pk=req.pk).update(account_id=pinned)


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0047_transfer_request"),
        ("ledger", "0069_resale_signatory"),
    ]

    operations = [
        migrations.AddField(
            model_name="resalerequest",
            name="account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="community.account",
            ),
        ),
        migrations.RunPython(pin_open_requests, migrations.RunPython.noop),
    ]
