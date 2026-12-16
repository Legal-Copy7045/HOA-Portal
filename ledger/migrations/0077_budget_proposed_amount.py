import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

from core.append_only import append_only_trigger_operations

# Owner 2026-12-15: a draft budget has ONE reserve contribution line, the rest
# of the assessment. Drafts that carry more than one (the board's "Reserve
# contribution" beside "Reserve contribution (the rest of the assessment)")
# get them folded into one with the same total, so each draft still balances
# as before; Balance to Zero then makes it the rest of the proposed amount.
# Adopted budgets are kept as adopted (append-only versions).


def merge_reserve_lines(apps, schema_editor):
    Budget = apps.get_model("ledger", "Budget")
    BudgetLine = apps.get_model("ledger", "BudgetLine")
    for budget in Budget.objects.filter(status="draft"):
        lines = list(
            BudgetLine.objects.filter(budget=budget, role="reserve").order_by("name", "id")
        )
        if not lines:
            continue
        keep, extra = lines[0], lines[1:]
        months = [0] * 12
        total = 0
        for line in lines:
            total += line.annual_cents
            if line.month_cents:
                for i, c in enumerate(line.month_cents[:12]):
                    months[i] += c
            else:
                base = line.annual_cents // 12
                for i in range(12):
                    months[i] += base
                months[11] += line.annual_cents - base * 12
        BudgetLine.objects.filter(pk=keep.pk).update(
            name="Reserve contribution",
            annual_cents=total,
            month_cents=months if any(x.month_cents for x in lines) else [],
        )
        BudgetLine.objects.filter(pk__in=[x.pk for x in extra]).delete()


def propose_drafted_amounts(apps, schema_editor):
    """Review BUG-001 (0.115): every draft keeps the monthly amount its
    assessment income was drafted on, recorded as its proposed amount, so the
    merged reserve line stays the rest of that amount instead of the next
    Balance to Zero lowering both to today's amount or the operating need."""
    Budget = apps.get_model("ledger", "Budget")
    BudgetLine = apps.get_model("ledger", "BudgetLine")
    Lot = apps.get_model("community", "Lot")
    count = Lot.objects.count()
    if not count:
        return
    for budget in Budget.objects.filter(status="draft", proposed_monthly_cents__isnull=True):
        income = sum(
            BudgetLine.objects.filter(
                budget=budget, kind="income", income_source="assessments"
            ).values_list("annual_cents", flat=True)
        )
        if income > 0:
            Budget.objects.filter(pk=budget.pk).update(
                proposed_monthly_cents=-(-income // (count * 12))
            )


def hold_unresolved_changes(apps, schema_editor):
    """Owner 2026-12-15: the monthly amount changes only by a board
    resolution. A change typed on Community settings without one, for a month
    still to come and not cancelled, is held: it never applies and the board
    may only cancel it. The month is the portal's local month, as
    ``dues.this_month`` reads it (PR review: never the server's date)."""
    from django.utils import timezone

    AssessmentRate = apps.get_model("ledger", "AssessmentRate")
    AssessmentRateHold = apps.get_model("ledger", "AssessmentRateHold")
    this_month = timezone.localdate().replace(day=1)
    # Review BUG-003: a first amount (nothing in effect yet) is setup, not a
    # change, so it is not held.
    if not AssessmentRate.objects.filter(
        cancellation__isnull=True, effective_month__lte=this_month
    ).exists():
        return
    for rate in AssessmentRate.objects.filter(
        source="rule",
        resolution__isnull=True,
        created_by__isnull=False,
        effective_month__gt=this_month,
        cancellation__isnull=True,
    ):
        AssessmentRateHold.objects.create(rate=rate)


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0076_history_close"),
        ("governance", "0026_signing_capacity"),
        ("community", "0053_resident_in_directory"),
    ]

    operations = [
        migrations.AddField(
            model_name="budget",
            name="proposed_monthly_cents",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="budget",
            name="paying_homes",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(merge_reserve_lines, migrations.RunPython.noop),
        migrations.RunPython(propose_drafted_amounts, migrations.RunPython.noop),
        migrations.AddField(
            model_name="assessmentratecancel",
            name="resolution",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="governance.resolution",
            ),
        ),
        migrations.AddField(
            model_name="assessmentratecancel",
            name="resolution_ref",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.CreateModel(
            name="AssessmentRateHold",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "rate",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="hold",
                        to="ledger.assessmentrate",
                    ),
                ),
            ],
            options={"ordering": ["created_at", "id"]},
        ),
        *append_only_trigger_operations("ledger_assessmentratehold"),
        migrations.RunPython(hold_unresolved_changes, migrations.RunPython.noop),
    ]
