"""An owner who keeps a payment plan and pays each month's charge is asked for nothing more, and
the plan lasts to its last installment (D-PLAN-KEPT); money that paid an opening balance pays no
later month a second time (D-PAID-ONCE). Fictional data only."""

import datetime

import pytest
from django.utils import timezone

from community.tests.factories import make_member, owned_lot
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import (
    allocation,
    collection_policy,
    payment_plans,
    plan_money,
    services,
    statement_email,
)
from ledger import late_fee_auto as auto
from ledger.models import BankConnection, EntryKind, LedgerEntry
from ledger.tests.test_late_fee_auto import LIMITS, on_day, rule
from operations.standing_specs import LATE_FEES
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
D = datetime.date
DUES, DEBT = 40_00, 600_00


@pytest.fixture
def plan():
    """$600.00 owed; six installments of $100.00 on the 10th, from February; $40.00 a month."""
    FeatureSetting.objects.update_or_create(key="payment_plans", defaults={"enabled": True})
    with on_day(2027, 1, 20):
        rule("dues.monthly_cents", DUES)
        rule("dues.due_day", 1)
        rule("collections.courtesy_reminder_day", 10)
        board, second = make_member(board=True), make_member(board=True)
        lot = owned_lot()
        services.post_charge(
            lot=lot,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=DEBT,
            description="Balance before the portal",
            actor=SYSTEM,
        )
        case = services.open_case(lot=lot, actor=board)
        rows = payment_plans.even_installments(DEBT, 6, D(2027, 2, 10))
        made = payment_plans.prepare(case, installments=rows, actor=board)
        payment_plans.approve(made, actor=second)
    made.board = board
    return made


def _month(plan, month, *, pays):
    """The 1st, a payment on the 10th, then what is asked on the 26th."""
    with on_day(2027, month, 1):
        services.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
        payment_plans.check_plans()
    if pays:
        with on_day(2027, month, 10):
            services.record_payment(
                lot=plan.lot,
                amount_cents=pays,
                received_on=D(2027, month, 10),
                reference=f"c{month}",
                actor=plan.board,
            )
    with on_day(2027, month, 26):
        payment_plans.check_plans()
        return _asked(plan, month)


def _asked(plan, month):
    with system_access("t"):
        account = plan.account
    line = statement_email.month_line(account, year=2027, month=month)
    return line.to_pay_cents, collection_policy.reminder_asks(plan.lot_id, timezone.localdate())


def test_a_kept_plan_asks_for_nothing_more_and_lasts_to_its_end(plan):
    for month in range(2, 7):
        assert _month(plan, month, pays=100_00 + DUES) == (0, 0), month
        assert payment_plans.status(plan) == "active", month
        with on_day(2027, month, 26):
            shown = payment_plans.overview(plan)
        assert shown["paid_cents"] == (month - 1) * 100_00
        assert [r["status"] for r in shown["schedule"]].count("met") == month - 1
    assert _month(plan, 7, pays=100_00 + DUES) == (0, 0)
    assert payment_plans.status(plan) == "completed"
    assert services.balance(plan.lot_id) == 0


def test_before_the_payment_the_month_and_the_installment_are_asked_for(plan):
    _month(plan, 2, pays=100_00 + DUES)
    with on_day(2027, 3, 1):
        services.post_monthly_assessments(year=2027, month=3, actor=SYSTEM)
        assert _asked(plan, 3)[0] == DUES  # the installment is due on the 10th
    with on_day(2027, 3, 10):
        assert _asked(plan, 3)[0] == DUES + 100_00


def test_a_month_left_unpaid_is_still_asked_for(plan):
    assert _month(plan, 2, pays=100_00)[0] == DUES
    assert _month(plan, 3, pays=100_00)[0] == 2 * DUES


def test_paying_the_whole_debt_early_ends_the_plan(plan):
    _month(plan, 2, pays=DEBT + DUES)
    assert payment_plans.status(plan) == "completed"


def test_paying_ahead_moves_the_next_installment(plan):
    _month(plan, 2, pays=200_00 + DUES)
    with on_day(2027, 2, 26):
        assert payment_plans.not_due_yet(plan)[1]["installment"].number == 3
        assert payment_plans.overview(plan)["paid_cents"] == 200_00


def test_an_installment_is_never_paid_by_the_months_charges(plan):
    """The books put $700.00 on the $600.00 debt by June, dues included; July isn't paid."""
    for month in range(2, 7):
        _month(plan, month, pays=100_00 + DUES)
    asked = _month(plan, 7, pays=0)
    with on_day(2027, 7, 10):
        assert payment_plans.schedule(plan)[-1]["status"] == "due"
        assert payment_plans.overview(plan)["paid_cents"] == 500_00
    assert asked[0] == 100_00 + DUES
    assert payment_plans.status(plan) == "active"
    with on_day(2027, 9, 30):
        payment_plans.check_plans()
    assert payment_plans.status(plan) == "defaulted"


def test_a_statement_says_the_month_that_is_open(plan):
    for month in (2, 3):
        _month(plan, month, pays=100_00 + DUES)
    with on_day(2027, 4, 10):
        services.post_monthly_assessments(year=2027, month=4, actor=SYSTEM)
        stands = plan_money.standing(plan, timezone.localdate())
        left = LedgerEntry.objects.unscoped("t").filter(pk__in=stands.others)
        assert list(left.values_list("period", flat=True)) == ["2027-04"]


def test_a_cost_the_law_put_first_waits_until_the_plan_ends(plan):
    _month(plan, 2, pays=100_00 + DUES)
    with on_day(2027, 3, 1), system_access("t"):
        LedgerEntry.objects.create(
            lot=plan.lot,
            account_id=plan.account_id,
            kind=EntryKind.LEGAL_COST,
            amount_cents=10_00,
            posted_on=D(2027, 3, 1),
            description="Letter",
        )
    for month in range(3, 7):
        assert _month(plan, month, pays=100_00 + DUES) == (0, 0), month
    assert _month(plan, 7, pays=100_00 + DUES) == (10_00, 10_00)  # the plan is over
    assert payment_plans.status(plan) == "completed"


def test_a_plan_paid_ahead_ends_only_when_the_new_month_is_paid_too(plan):
    with on_day(2027, 2, 1):
        services.post_monthly_assessments(year=2027, month=2, actor=SYSTEM)
        services.record_payment(
            lot=plan.lot,
            amount_cents=DEBT + 10_00,
            received_on=D(2027, 2, 1),
            reference="c1",
            actor=plan.board,
        )
        payment_plans.check_plans()
        assert payment_plans.status(plan) == "active"
        shown = payment_plans.schedule(plan)[-1]
        assert shown["status"] == "upcoming"


def test_months_held_at_go_live_dont_hide_an_unpaid_one(plan, monkeypatch):
    """The reminder leaves out the plan's opening balance once, not twice."""
    from ledger import go_live

    monkeypatch.setattr(go_live, "held_before", lambda today: D(2027, 2, 1))
    assert _month(plan, 2, pays=100_00) == (DUES, DUES)


def _paid_early(plan, day, cents, reference, **kw):
    with on_day(day.year, day.month, day.day):
        return services.record_payment(
            lot=plan.lot,
            amount_cents=cents,
            received_on=day,
            reference=reference,
            actor=plan.board,
            **kw,
        )


def test_paying_a_few_days_before_the_month_pays_that_month(plan):
    early = [D(2027, 1, 30), D(2027, 2, 27), D(2027, 3, 28), D(2027, 4, 28), D(2027, 5, 29)]
    for month, day in enumerate(early, start=2):
        _paid_early(plan, day, 100_00 + DUES, f"e{month}")
        assert _month(plan, month, pays=0) == (0, 0), month
    assert payment_plans.status(plan) == "active"
    with on_day(2027, 6, 26):
        assert payment_plans.overview(plan)["paid_cents"] == 500_00


def test_a_cost_added_never_leaves_an_early_payers_last_installment_short(plan):
    early = [D(2027, 1, 30), D(2027, 2, 27), D(2027, 3, 28), D(2027, 4, 28), D(2027, 5, 29)]
    for month, day in enumerate([*early, D(2027, 6, 28)], start=2):
        _paid_early(plan, day, 100_00 + DUES, f"e{month}")
        if month == 3:
            with on_day(2027, 3, 1), system_access("t"):
                LedgerEntry.objects.create(
                    lot=plan.lot,
                    account_id=plan.account_id,
                    kind=EntryKind.LEGAL_COST,
                    amount_cents=10_00,
                    posted_on=D(2027, 3, 1),
                    description="Letter",
                )
        _month(plan, month, pays=0)
    with on_day(2027, 7, 26):
        assert payment_plans.overview(plan)["paid_cents"] == DEBT
    assert payment_plans.status(plan) == "completed"


def test_money_sent_for_a_month_pays_it_although_it_came_first(plan):
    _month(plan, 2, pays=100_00 + DUES)
    with on_day(2027, 3, 1), system_access("t"):
        services.post_monthly_assessments(year=2027, month=3, actor=SYSTEM)
        march = LedgerEntry.objects.get(lot=plan.lot, period="2027-03")
    with on_day(2027, 3, 2):
        services.record_payment(
            lot=plan.lot,
            amount_cents=DUES,
            received_on=D(2027, 2, 15),
            reference="m",
            apply_to=[march.pk],
            actor=plan.board,
        )
    with on_day(2027, 3, 5):
        stands = plan_money.standing(plan, timezone.localdate())
    assert march.pk not in stands.others


def test_money_sent_for_a_charge_dated_later_pays_no_installment(plan):
    with on_day(2027, 2, 5), system_access("t"):
        march = LedgerEntry.objects.create(
            lot=plan.lot,
            account_id=plan.account_id,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=DUES,
            posted_on=D(2027, 3, 1),
            description="Gate key",
        )
        services.record_payment(
            lot=plan.lot,
            amount_cents=DEBT,
            received_on=D(2027, 2, 5),
            reference="k",
            apply_to=[march.pk],
            actor=plan.board,
        )
        assert payment_plans.toward_plan(plan) == DEBT - DUES
        payment_plans.check_plans()
        assert payment_plans.status(plan) == "active"


def test_a_payment_on_its_way_pays_the_charge_it_was_sent_for(plan):
    with on_day(2027, 2, 1), system_access("t"):
        services.post_monthly_assessments(year=2027, month=2, actor=SYSTEM)
        february = LedgerEntry.objects.get(lot=plan.lot, period="2027-02")
    with on_day(2027, 2, 12):
        today = timezone.localdate()
        assert february.pk in plan_money.standing(plan, today, coming=DUES).others
        stands = plan_money.standing(plan, today, coming=DUES, coming_for=[(DUES, [february.pk])])
        assert not stands.others and stands.open[0] == 100_00
        later = LedgerEntry.objects.create(
            lot=plan.lot,
            account_id=plan.account_id,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=DUES,
            posted_on=D(2027, 3, 1),
            description="Gate key",
        )
        stands = plan_money.standing(plan, today, coming=DUES, coming_for=[(DUES, [later.pk])])
        assert february.pk in stands.others and stands.open[0] == 100_00


def test_the_last_installment_with_its_payment_on_the_way_is_not_demanded(plan):
    for month in range(2, 7):
        _month(plan, month, pays=100_00 + DUES)
    with on_day(2027, 7, 10):
        account = plan.account_id
        words = payment_plans.statement_words(plan.lot_id, account, timezone.localdate())[1]
        assert words.endswith("Please pay it now.")
        words = payment_plans.statement_words(
            plan.lot_id, account, timezone.localdate(), coming=100_00
        )[1]
        assert "last installment" in words and words.endswith("on its way covers it.")


def test_a_payment_made_twice_and_refunded_is_not_asked_for(plan):
    _month(plan, 2, pays=100_00 + DUES)
    _paid_early(plan, D(2027, 2, 27), 100_00 + DUES, "again")
    with on_day(2027, 2, 28), system_access("t"):
        LedgerEntry.objects.create(
            lot=plan.lot,
            account_id=plan.account_id,
            kind=EntryKind.REFUND,
            amount_cents=100_00 + DUES,
            posted_on=D(2027, 2, 28),
            description="Refund",
        )
        assert _asked(plan, 2) == (0, 0)
    with on_day(2027, 2, 28):
        assert payment_plans.overview(plan)["paid_cents"] == 100_00


def test_a_returned_checks_unused_credit_is_not_a_debt(paid_before, monkeypatch):
    plan, held = paid_before(monkeypatch)
    held.clear()
    with on_day(2027, 1, 14):
        services.reverse_entry(plan.check, reason="Returned check", actor=plan.board)
    with on_day(2027, 1, 26):
        assert services.balance(plan.lot_id) == 300_00 + DUES
        assert _asked(plan, 1) == (DUES, DUES)


@pytest.fixture
def paid_before():
    """January's $40.00 paid by a check on the 5th, then a $300.00 debt on a plan, with $50.00
    more in credit when ``credit`` is asked for."""

    def make(monkeypatch=None):
        FeatureSetting.objects.update_or_create(key="payment_plans", defaults={"enabled": True})
        with on_day(2027, 1, 5):
            rule("dues.monthly_cents", DUES)
            rule("dues.due_day", 1)
            rule("collections.courtesy_reminder_day", 10)
            board, second = make_member(board=True), make_member(board=True)
            lot = owned_lot()
            services.post_monthly_assessments(year=2027, month=1, actor=SYSTEM)
            cents = DUES + (50_00 if monkeypatch else 0)
            check = services.record_payment(
                lot=lot, amount_cents=cents, received_on=D(2027, 1, 5), reference="1", actor=board
            )
        if monkeypatch:  # a refund of the $50.00 is approved, not sent yet
            held = {check.account_id: 50_00}
            monkeypatch.setattr(
                "payments.services.approved_refunds_by_account", lambda lot_id: dict(held)
            )
        with on_day(2027, 1, 10):
            services.post_charge(
                lot=lot,
                kind=EntryKind.OTHER_CHARGE,
                amount_cents=300_00,
                description="Balance before the portal",
                actor=SYSTEM,
            )
            case = services.open_case(lot=lot, actor=board)
            rows = payment_plans.even_installments(300_00, 3, D(2027, 2, 10))
            made = payment_plans.prepare(case, installments=rows, actor=board)
            payment_plans.approve(made, actor=second)
        made.board, made.check = board, check
        return (made, held) if monkeypatch else made

    return make


def test_a_check_from_before_the_plan_that_bounces_is_asked_for(paid_before):
    from ledger import letters

    plan = paid_before()
    with on_day(2027, 1, 14):
        services.reverse_entry(plan.check, reason="Returned check", actor=plan.board)
    with on_day(2027, 1, 26):
        assert _asked(plan, 1) == (DUES, DUES)
        with system_access("t"):
            paras, _due = letters.statement_paragraphs(plan.lot, as_of=D(2027, 1, 26))
        assert "Past due since" in " ".join(str(p) for p in paras)


def test_credit_whose_refund_is_canceled_pays_the_plan(paid_before, monkeypatch):
    plan, held = paid_before(monkeypatch)
    held.clear()
    with on_day(2027, 1, 20):
        allocation.release_held(plan.lot_id)
        assert payment_plans.overview(plan)["paid_cents"] == 50_00
    for month, pays in ((2, 50_00 + DUES), (3, 100_00 + DUES), (4, 100_00 + DUES)):
        assert _month(plan, month, pays=pays) == (0, 0), month
    assert payment_plans.status(plan) == "completed"
    assert services.balance(plan.lot_id) == 0


def test_a_refund_paid_by_the_credit_kept_for_it_is_not_asked_for(paid_before, monkeypatch):
    plan, held = paid_before(monkeypatch)
    with on_day(2027, 1, 20), system_access("t"):
        LedgerEntry.objects.create(
            lot=plan.lot,
            account_id=plan.account_id,
            kind=EntryKind.REFUND,
            amount_cents=50_00,
            posted_on=D(2027, 1, 20),
            description="Refund",
        )
    held.clear()
    for month in (2, 3, 4):
        assert _month(plan, month, pays=100_00 + DUES) == (0, 0), month
    assert payment_plans.status(plan) == "completed"


@pytest.fixture
def late_fees():
    with on_day(2027, 1, 20):
        board, second = make_member(board=True), make_member(board=True)
        for key, value in (
            ("golive.first_charge_on", "2027-02-01"),
            ("golive.grace_start", "2027-02-01"),
            ("golive.grace_end", "2027-02-28"),
            ("golive.grace_all_charges", "true"),
            ("dues.monthly_cents", DUES),
            ("late_fee.cents", 25_00),
            ("late_fee.grace_days", 15),
        ):
            rule(key, value)
        turn_on(LATE_FEES, by=board, second=second, limits=LIMITS, days=1)
        BankConnection.objects.create(
            provider="file", display_name="Op", created_by=board, last_synced_at=timezone.now()
        )
    return board


def _charge(lot, cents, day):
    with on_day(2027, *day):
        services.post_charge(
            lot=lot,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=cents,
            description="Balance before the portal",
            actor=SYSTEM,
        )


def _fees(lot, board, *, pays, months=(2, 3, 4)):
    """Months that got a late fee when ``pays`` is all the home ever paid, on February 5."""
    for month in months:
        with on_day(2027, month, 1):
            services.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
        if month == months[0]:
            with on_day(2027, month, 5):
                services.record_payment(
                    lot=lot,
                    amount_cents=pays,
                    received_on=D(2027, month, 5),
                    reference="501",
                    actor=board,
                )
        with on_day(2027, month, 20):
            BankConnection.objects.update(last_synced_at=timezone.now())
            auto.run()
    rows = LedgerEntry.objects.unscoped("t").filter(lot=lot, kind="late_fee")
    return sorted(rows.values_list("period", flat=True))


@pytest.mark.parametrize("opening", [0, 300_00])
def test_a_home_that_stops_paying_gets_its_late_fees(late_fees, opening):
    lot = owned_lot()
    if opening:
        _charge(lot, opening, (1, 20))
    got = _fees(lot, late_fees, pays=opening + DUES)
    assert got == ["2027-03", "2027-04"]


def test_a_part_of_a_month_beside_an_old_balances_payment_hides_no_late_fee(late_fees):
    lot = owned_lot()
    _charge(lot, 300_00, (1, 20))
    with on_day(2027, 2, 5):
        services.record_payment(
            lot=lot,
            amount_cents=DUES // 2,
            received_on=D(2027, 2, 5),
            reference="half",
            actor=late_fees,
        )
    assert _fees(lot, late_fees, pays=300_00) == ["2027-03", "2027-04"]


def test_months_paid_ahead_are_spared_although_a_later_charge_took_some(late_fees):
    lot = owned_lot()
    with on_day(2027, 2, 1):
        services.post_monthly_assessments(year=2027, month=2, actor=SYSTEM)
    with on_day(2027, 2, 5):
        services.record_payment(
            lot=lot,
            amount_cents=3 * DUES,
            received_on=D(2027, 2, 5),
            reference="501",
            actor=late_fees,
        )
    _charge(lot, 10_00, (2, 10))  # owed only after the money came
    for month in (3, 4):
        with on_day(2027, month, 1):
            services.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
        with on_day(2027, month, 20):
            BankConnection.objects.update(last_synced_at=timezone.now())
            auto.run()
    assert not LedgerEntry.objects.unscoped("t").filter(lot=lot, kind="late_fee").exists()


@pytest.mark.parametrize("parts", [1, 2], ids=["one_payment", "split_by_co_owners"])
def test_dues_paid_well_ahead_beside_an_old_balance_bring_no_late_fee(late_fees, parts):
    """The law puts each $40.00 on the old $300.00; the owner still paid every month in time."""
    lot = owned_lot()
    _charge(lot, 300_00, (1, 20))
    for month in range(2, 7):
        with on_day(2027, month, 1):
            services.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
            BankConnection.objects.update(last_synced_at=timezone.now())
        if month < 5:  # for the next month, more than ten days before it; then they stop
            with on_day(2027, month, 15):
                for part in range(parts):
                    services.record_payment(
                        lot=lot,
                        amount_cents=DUES * (2 if month == 2 else 1) // parts,
                        received_on=D(2027, month, 15),
                        reference=f"5{month}{part}",
                        actor=late_fees,
                    )
        with on_day(2027, month, 20):
            BankConnection.objects.update(last_synced_at=timezone.now())
            auto.run()
    rows = LedgerEntry.objects.unscoped("t").filter(lot=lot, kind="late_fee")
    assert list(rows.values_list("period", flat=True)) == ["2027-06"]
