from django.db import migrations
from django.utils import timezone

# 0.102.0 review BUG-001: ledger 0072 moved resale.capital_contribution_fund
# from "operating" to "reserve" with a queryset update, so the rule's history
# had no row for the change and its updated date still named the old choice.
# Record the change now (0072 is applied and never edited). Idempotent: a rule
# whose history already shows "reserve" is left alone.
KEY = "resale.capital_contribution_fund"
MARK = "Changed from operating to reserve in 0.101.0"
REASON = "0.101.0 moved capital contributions to reserve"


def record_reserve_move(apps, schema_editor):
    GoverningRule = apps.get_model("community", "GoverningRule")
    History = apps.get_model("community", "HistoricalGoverningRule")
    rule = GoverningRule.objects.filter(key=KEY, value="reserve").first()
    if rule is None or not (rule.notes or "").startswith(MARK):
        return
    latest = History.objects.filter(id=rule.pk).order_by("-history_date", "-history_id").first()
    if latest is not None and latest.value == "reserve":
        return
    when = timezone.now()
    GoverningRule.objects.filter(pk=rule.pk).update(updated_at=when, updated_by=None)
    History.objects.create(
        id=rule.pk,
        key=rule.key,
        value=rule.value,
        citation=rule.citation,
        notes=rule.notes,
        updated_by_id=None,
        updated_at=when,
        history_date=when,
        history_type="~",
        history_change_reason=REASON,
        history_user_id=None,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0049_lot_map_settings"),
        ("ledger", "0072_budget_keep_assessment_capital"),
    ]

    operations = [migrations.RunPython(record_reserve_move, migrations.RunPython.noop)]
