"""B4 (0.104.0): the setup wizard's "Meetings and voting" step is four steps and
"Records, resale and board offices" three. Each run that recorded the old step
done or skipped gets the same record, at the same time and by the same person,
for each new step split out of it, so its progress stays as it was. New rows
only: setup records are append-only (D51)."""

from django.db import migrations

SPLIT_FROM = {
    "votes": "governance",
    "board_decisions": "governance",
    "governance_calendar": "governance",
    "resale": "governance_records",
    "offices": "governance_records",
}


def carry_over(apps, schema_editor):
    Record = apps.get_model("community", "SetupStepRecord")
    latest = {}
    for rec in Record.objects.filter(
        step__in=set(SPLIT_FROM.values()), action__in=["completed", "skipped"]
    ).order_by("run", "at", "id"):
        latest[(rec.run, rec.step)] = rec
    have = set(Record.objects.filter(step__in=SPLIT_FROM).values_list("run", "step"))
    for new_key, old_key in SPLIT_FROM.items():
        for (run, step), rec in latest.items():
            if step == old_key and (run, new_key) not in have:
                Record.objects.create(
                    run=run, step=new_key, action=rec.action, by_id=rec.by_id, at=rec.at
                )


class Migration(migrations.Migration):
    dependencies = [("community", "0050_capital_fund_history")]

    operations = [migrations.RunPython(carry_over, migrations.RunPython.noop)]
