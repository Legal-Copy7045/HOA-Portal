# 0.89.0 (owner 2026-12-09, D192): a governing document's "amended through" date and
# recording reference, listed on the resale certificate.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0015_records_request_documents"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="amended_through",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="document",
            name="recording_reference",
            field=models.CharField(blank=True, max_length=200),
        ),
    ]
