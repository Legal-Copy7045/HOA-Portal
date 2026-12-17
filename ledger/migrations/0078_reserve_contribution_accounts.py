# The reserve contribution is a transfer between the funds, never an expense
# (owner 2026-12-16, "make it part of the standard CoA"). Before this, a
# budget prepared from the reserve plan carried it on an expense line coded
# RESERVE, so the chart of accounts listed "RESERVE Reserve contribution"
# under "Needs a number" and offered to merge it into an expense heading.
#
# Every install, whatever its dates:
# * "2960 Due to the reserve fund" (operating) and "1960 Due from the
#   operating fund" (reserve), which the books already post the held
#   contribution to (D-RESERVE-DUE), become standard accounts of the chart.
# * The RESERVE expense line is switched off; its chart account is retired
#   into 3900 Transfers between funds (where the contribution is booked),
#   unless an invoice was coded to it (then it stays for the board to fix).
# * Draft budgets' lines on it become the one reserve contribution line
#   (no expense line). Adopted budgets are kept as adopted (append-only).
from django.db import migrations

DUE_TO = ("2960", "Due to the reserve fund", "liability", "operating")
DUE_FROM = ("1960", "Due from the operating fund", "asset", "reserve")
# What the reserve owes operating (finance review F1/F16, owner 2026-12-16).
DUE_TO_OP = ("2970", "Due to the operating fund", "liability", "reserve")
DUE_FROM_RES = ("1970", "Due from the reserve fund", "asset", "operating")
TRANSFERS = ("3900", "Transfers between funds")


def _standard(ChartAccount, number, name, kind, fund):
    found = ChartAccount.objects.filter(number=number).first()
    if found is None:
        # Found earlier without a number (its number held by another account):
        # left for the chart's own sync, which lists it under Needs a number.
        if ChartAccount.objects.filter(found_as=f"{number} {name}").exists():
            return
        ChartAccount.objects.create(
            number=number, name=name, kind=kind, fund=fund, fixed=True, active=True
        )
    elif found.name == name:
        ChartAccount.objects.filter(pk=found.pk).update(
            kind=kind, fund=fund, fixed=True, active=True, merged_into=None
        )


def _fold_reserve_lines(BudgetLine, budget_id):
    lines = list(
        BudgetLine.objects.filter(budget_id=budget_id, role="reserve").order_by("name", "id")
    )
    if len(lines) < 2:
        return
    keep, extra = lines[0], lines[1:]
    months, total = [0] * 12, 0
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


def forwards(apps, schema_editor):
    ChartAccount = apps.get_model("ledger", "ChartAccount")
    BudgetLine = apps.get_model("ledger", "BudgetLine")
    ExpenseCategory = apps.get_model("operations", "ExpenseCategory")
    Invoice = apps.get_model("operations", "Invoice")

    # A chart not built yet (a new install) gets them from its first sync,
    # which also groups a fresh chart under the standard headings.
    if ChartAccount.objects.exists():
        _standard(ChartAccount, *DUE_TO)
        _standard(ChartAccount, *DUE_FROM)
        _standard(ChartAccount, *DUE_TO_OP)
        _standard(ChartAccount, *DUE_FROM_RES)

    legacy = ExpenseCategory.objects.filter(code="RESERVE").first()
    if legacy is None:
        return
    ExpenseCategory.objects.filter(pk=legacy.pk).update(active=False)

    drafts = list(
        BudgetLine.objects.filter(category=legacy, budget__status="draft").values_list(
            "pk", "budget_id"
        )
    )
    if drafts:
        BudgetLine.objects.filter(pk__in=[pk for pk, _b in drafts]).update(
            category=None, role="reserve", kind="expense"
        )
        for budget_id in {b for _pk, b in drafts}:
            _fold_reserve_lines(BudgetLine, budget_id)

    if Invoice.objects.filter(category=legacy).exists():
        return
    if not ChartAccount.objects.exists():
        return  # the first sync lists it retired (its expense line is off)
    transfers = ChartAccount.objects.filter(number=TRANSFERS[0]).first()
    if transfers is None:
        transfers = ChartAccount.objects.create(
            number=TRANSFERS[0], name=TRANSFERS[1], kind="equity", fixed=True, active=True
        )
    label = f"{legacy.code} {legacy.name}"
    ChartAccount.objects.filter(number__isnull=True, found_as=label).update(
        merged_into=transfers, active=False
    )


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0077_budget_proposed_amount"),
        ("operations", "0026_disbursement_register"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
