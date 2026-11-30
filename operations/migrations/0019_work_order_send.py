import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

from core.append_only import append_only_trigger_operations


class Migration(migrations.Migration):
    dependencies = [
        ("operations", "0018_finextras_insurance_proceeds"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkOrderSend",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sent_by_role", models.CharField(max_length=24)),
                ("included_owner_contact", models.BooleanField(default=False)),
                ("typed_address", models.BooleanField(default=False)),
                ("saved_to_vendor", models.BooleanField(default=False)),
                ("message_id", models.CharField(blank=True, max_length=200)),
                ("sent_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "sent_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "vendor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="operations.vendor",
                    ),
                ),
                (
                    "work_order",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sends",
                        to="operations.workorder",
                    ),
                ),
            ],
            options={"ordering": ["-sent_at", "-pk"]},
        ),
        *append_only_trigger_operations("operations_workordersend"),
    ]
