"""Leftover fixes in the books, late fees and statements, each named by the issue it closes.
Fictional data only."""

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.models import Account
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import collection_policy as cp
from ledger import (
    interest,
    late_fee_auto,
    letters,
    models,
    payment_plans,
    payoff,
    prepaid_gap,
    reserve_due,
    services,
    statement_again,
    statement_email,
)
from ledger.models import StatementEmail
from ledger.models_statement_send import StatementSend
from ledger.tests.test_collection_auto import owe
from ledger.tests.test_finance_options import w as options  # noqa: F401 (fixture)
from ledger.tests.test_late_fee_auto import bank_payment, f, on_day  # noqa: F401 (fixture)
from ledger.tests.test_payoff_page import (  # noqa: F401 (fixtures)
    _ask,
    _charge,
    _issue,
    _late_by_itself,
    _rules_before_0870,
    days_ago,
    home,
    mid_month,
    w,
)
from ledger.tests.test_prepaid_gap import (
    _amount,
    _gap,
    _late,
    _late_rules,
    _pay_ahead,
    _post,
    _yearly,
)
from ledger.tests.test_prepaid_gap import w as ahead  # noqa: F401 (fixture)
from ledger.tests.test_statement_again import (  # noqa: F401 (fixtures)
    CASEY,
    _bounce,
    _home,
    _month,
    _signs_in,
    real_backend,
    refuse,
    signed_up,
)
from payments.models import CheckoutState, StripePayment

pytestmark = pytest.mark.django_db
D = datetime.date


def _noon(year, month, day):
    return datetime.datetime(year, month, day, 12, tzinfo=timezone.get_default_timezone())


def _at(year, month, day):
    return time_machine.travel(_noon(year, month, day), tick=True)


@pytest.fixture
def july():
    with _at(2027, 7, 20):
        yield


@pytest.fixture
def december():
    with _at(2027, 12, 15):
        yield


# --- Late fees ----------------------------------------------------------------------------------


@pytest.mark.usefixtures("july")
def test_a_payment_refused_months_later_still_lists_its_month(f):  # noqa: F811
    """#759: the bank took July's payment back in October, when nobody looked at July."""
    paying = bank_payment(f["late"], 45_00, D(2027, 7, 14))
    with on_day(2027, 10, 5):
        assert late_fee_auto.rows(timezone.localdate()) == []
        paying.state, paying.state_changed_at = CheckoutState.FAILED, timezone.now()
        paying.save()
        [row] = late_fee_auto.rows(timezone.localdate())
        assert (row["lot"], row["entry"].period) == (f["late"], "2027-07")
        assert late_fee_auto.post_by_hand(timezone.localdate(), actor=f["board"]) == 1
        assert late_fee_auto.rows(timezone.localdate()) == []


@pytest.mark.usefixtures("july")
def test_a_new_refusal_brings_back_no_month_refused_long_ago(f):  # noqa: F811
    """Release review SIR-501: a payment refused in October made the portal look at July
    again, whose own payment the bank had refused in August."""
    old = bank_payment(f["late"], 45_00, D(2027, 7, 14))
    with on_day(2027, 8, 3):
        old.state, old.state_changed_at = CheckoutState.FAILED, timezone.now()
        old.save()
    new = bank_payment(f["late"], 1_00, D(2027, 9, 30))
    with on_day(2027, 10, 5):
        new.state, new.state_changed_at = CheckoutState.FAILED, timezone.now()
        new.save()
        today = timezone.localdate()
        assert D(2027, 7, 1) in late_fee_auto.refused_months(D(2027, 10, 1), D(2027, 10, 1))
        assert "2027-07" not in {r["entry"].period for r in late_fee_auto.rows(today)}


@pytest.mark.usefixtures("july")
def test_a_failed_payment_is_judged_by_the_day_it_was_sent(f):  # noqa: F811
    """#759: a month posted since took the payment in the look back, so July's fee was lost."""
    paying = bank_payment(f["late"], 45_00, D(2027, 7, 14))
    with on_day(2027, 7, 25):
        services.post_monthly_assessments(year=2027, month=6, actor=SYSTEM)
    with on_day(2027, 8, 3):
        paying.state, paying.state_changed_at = CheckoutState.FAILED, timezone.now()
        paying.save()
        rows = late_fee_auto.rows(timezone.localdate())
        assert (f["late"].pk, "2027-07") in {(r["lot"].pk, r["entry"].period) for r in rows}


@pytest.mark.usefixtures("july")
@pytest.mark.parametrize("posted_on", [D(2027, 7, 19), D(2027, 7, 15)])  # the 15th: entered later
def test_a_payment_that_cleared_late_still_counts_beside_a_refused_one(f, posted_on):  # noqa: F811
    """Release review SIR-001: two payments held the fee, one cleared after the last day in
    time, the other failed; the fee was lost because the first counted nowhere."""
    cleared = bank_payment(f["late"], 20_00, D(2027, 7, 14))
    refused = bank_payment(f["late"], 25_00, D(2027, 7, 14))
    entry = services.record_payment(
        lot=f["late"], amount_cents=20_00, received_on=posted_on, actor=f["board"]
    )
    StripePayment.objects.create(
        checkout=cleared,
        lot=f["late"],
        entry=entry,
        payment_intent_id="pi_1228",
        charge_id="ch_1228",
        method="bank",
        base_cents=20_00,
    )
    cleared.state = CheckoutState.PAID
    cleared.save()
    with on_day(2027, 8, 3):
        assert late_fee_auto.rows(timezone.localdate()) == []
        refused.state, refused.state_changed_at = CheckoutState.FAILED, timezone.now()
        refused.save()
        [row] = late_fee_auto.rows(timezone.localdate())
        assert (row["lot"], row["entry"].period) == (f["late"], "2027-07")


def test_a_payoff_page_has_the_late_fee_of_an_older_refused_month(home, mid_month, settings):  # noqa: F811
    """Release review SIR-509: the next daily run posted it, so the closing's check was short."""
    _late_by_itself(home, settings)
    _charge(home, 45_00, D(2027, 2, 1), period="2027-02", created_at=_noon(2027, 2, 1))
    obj = _ask(home)
    paying = bank_payment(home["lot"], 45_00, D(2027, 2, 10))

    def old_fees():
        found = payoff.figures(obj, mid_month).added
        return [x for x in found if x == ("Late fee", mid_month, 25_00)]

    def job():
        months = late_fee_auto._months(mid_month, late_fee_auto._since())
        return len(months.get((2027, 2), []))

    assert (len(old_fees()), job()) == (0, 0)
    paying.state, paying.state_changed_at = CheckoutState.FAILED, _noon(2027, 5, 8)
    paying.save()
    assert (len(old_fees()), job()) == (1, 1)


@pytest.mark.usefixtures("december")
def test_a_payment_after_the_amount_went_down_leaves_a_late_month_late(ahead):  # noqa: F811
    """#760: dearer months from before the payment were taken for a raise."""
    _late_rules()
    _amount(6000, D(2028, 1, 1))
    _amount(4000, D(2028, 3, 1))
    _post((2028, 1), (2028, 2), (2028, 3), (2028, 4))
    with _at(2028, 3, 1):
        services.record_payment(
            lot=ahead["lot"],
            amount_cents=165_00,
            received_on=D(2028, 3, 1),
            reference="1228",
            actor=ahead["board"],
        )
    assert _late(ahead["lot"], 2028, 4) == [35_00]


# --- Money paid ahead ---------------------------------------------------------------------------


@pytest.mark.usefixtures("december")
def test_a_raise_that_uses_the_money_up_exactly_is_explained(ahead):  # noqa: F811
    """#760: March was asked for in full and nobody read why."""
    _pay_ahead(ahead, 120_00)  # three months at $40.00, two at $60.00
    _amount(6000, D(2028, 1, 1))
    gap = _gap(ahead)
    assert (gap.due_on, gap.short_cents, gap.covered_cents) == (D(2028, 3, 1), 60_00, 0)
    assert "is used up before March 2028, so $60.00 is left to pay" in gap.text()


@pytest.mark.usefixtures("december")
def test_a_payment_made_after_the_raise_ends_with_its_months(ahead):  # noqa: F811
    _pay_ahead(ahead, 120_00)
    _amount(6000, D(2027, 12, 1))
    assert prepaid_gap.gap_for(ahead["account"], D(2027, 12, 15)) is None


@pytest.mark.usefixtures("december")
def test_the_paper_statement_leaves_a_raise_to_the_yearly_payment(ahead, monkeypatch):  # noqa: F811
    """#806: it said "Past due since" about what My account says may wait."""
    _pay_ahead(ahead, 120_00)
    _amount(4100, D(2028, 1, 1))
    _post((2028, 1), (2028, 2), (2028, 3))
    day = D(2028, 5, 20)

    def words():
        with system_access("t"):
            paras, _due = letters.statement_paragraphs(ahead["lot"], as_of=day)
        return " ".join(str(p) for p in paras)

    with _at(2028, 5, 20):
        assert "Past due since March 1, 2028" in words()
        _yearly(monkeypatch, D(2029, 1, 1))
        said = words()
        assert "The $3.00 the amount rose by can wait: your yearly automatic payment" in said
        assert "Past due since" not in said and "Pay by:" not in said
        _post((2028, 4))  # a whole month nobody paid ahead is asked for as before
        assert "Past due since April 1, 2028" in words()


# --- Payment plans and reminders ----------------------------------------------------------------


@pytest.fixture
def h(options):  # noqa: F811
    """A home with money past due."""
    lot = options["lot_b"]
    if (owed := services.balance(lot.pk)) <= 0:
        owe(lot, days=40, cents=90_00 - owed)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    return {**options, "lot": lot, "account": account}


def _plan(h):
    case = services.open_case(lot=h["lot"], actor=h["board"])
    _charges, total, _account = payment_plans.covered_charges(case)
    first = timezone.localdate() + datetime.timedelta(days=10)
    plan = payment_plans.prepare(
        case, installments=payment_plans.even_installments(total, 3, first), actor=h["board"]
    )
    payment_plans.approve(plan, actor=h["board2"])
    return plan


def test_send_reminder_now_leaves_out_what_a_kept_plan_covers(h):
    """#760: it asked for the whole debt; the automatic reminder already didn't."""
    _plan(h)
    with pytest.raises(cp.CollectionPolicyError, match="A payment plan or an automatic payment"):
        cp.send_reminder(h["lot"], actor=h["manager"])
    assert not mail.outbox


def test_the_paper_statement_says_what_a_fee_took_waits_for_the_plans_end(h, monkeypatch):
    """#763: with no later installment left, it asked for that part at once."""
    plan = _plan(h)
    today = timezone.localdate()
    monkeypatch.setattr(payment_plans, "not_due_yet", lambda *a, **k: (15_00, None))
    monkeypatch.setattr(payment_plans, "toward_plan", lambda *a: plan.total_cents)
    with system_access("t"):
        later, words = payment_plans.statement_words(h["lot"].pk, h["account"].pk, today)
    assert later == 15_00
    assert words.startswith("$15.00 of this is due when your payment plan ends.")


@pytest.mark.parametrize("last", [True, False])
def test_pay_by_is_said_only_for_an_installment_nobody_asked_for_yet(h, last):
    """Release review SIR-508: under "please pay it now" and "not due yet" stood today's
    date. A fee took $15.00 of the first installment."""
    _late_rules()
    today = timezone.localdate()
    due = [today + datetime.timedelta(days=n) for n in (5, 20, 50)]
    parts = [60_00, 30_00] if last else [30_00, 30_00, 30_00]
    case = services.open_case(lot=h["lot"], actor=h["board"])
    plan = payment_plans.prepare(
        case, installments=list(zip(due, parts, strict=False)), actor=h["board"]
    )
    payment_plans.approve(plan, actor=h["board2"])
    noon = datetime.time(12)
    with time_machine.travel(timezone.make_aware(datetime.datetime.combine(due[0], noon))):
        services.post_charge(
            lot=h["lot"],
            kind=models.EntryKind.LATE_FEE,
            amount_cents=15_00,
            description="Late fee",
            posted_on=due[0],
            actor=SYSTEM,
        )
        services.record_payment(
            lot=h["lot"], amount_cents=parts[0], received_on=due[0], actor=h["board"]
        )
    with (
        time_machine.travel(timezone.make_aware(datetime.datetime.combine(due[1], noon))),
        system_access("t"),
    ):
        paras, _due = letters.statement_paragraphs(h["lot"])
        said = " ".join(str(p) for p in paras)
        assert ("$15.00 of this is due when your payment plan ends." in said) is last
        assert ("Please pay it now." in said) is last
        assert ("Pay by:" in said) is not last


# --- Statements ---------------------------------------------------------------------------------


def _marker():
    with system_access("t"):
        return StatementEmail.objects.select_related("account").get()


@pytest.mark.parametrize(("period", "again"), [("2020-01", 1), (StatementSend.CURRENT, 0)])
def test_an_older_statement_sent_by_hand_does_not_replace_this_months(
    signed_up,  # noqa: F811
    refuse,  # noqa: F811
    django_capture_on_commit_callbacks,
    period,
    again,
):
    """#766: the refused statement of this month was never sent again."""
    _signs_in(_home(), CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    StatementSend.objects.create(
        account=_marker().account,
        channel=StatementSend.EMAIL,
        period=period,
        as_of=timezone.localdate(),
        emailed=1,
    )
    assert statement_again.run() == again


def test_a_letter_still_waiting_when_a_newer_statement_goes_is_not_made(
    signed_up,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    """#766: only the bounce itself looked for a newer statement, not the letter."""
    casey = _signs_in(_home(), CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    marker = _marker()
    with mock.patch.object(statement_email, "mail_instead"):
        _bounce(CASEY, django_capture_on_commit_callbacks)
    send = SimpleNamespace(period=marker.period, created_at=timezone.now())
    assert statement_email._owed_a_letter(marker.account, send) == {casey.pk}
    with system_access("t"):
        StatementEmail.objects.create(account=marker.account, period="2999-01", recipients=1)
    assert statement_email._owed_a_letter(marker.account, send) == set()


# --- Sales, interest and the reserve ------------------------------------------------------------


def test_an_own_payoff_page_is_called_a_payoff_page(home):  # noqa: F811
    """#763: refusals said "resale certificate" to somebody who never asked for one."""
    assert _ask(home).conflict_noun == "payoff page"
    assert _ask(home, "payoff_sale").conflict_noun == "payoff page"
    assert models.ResaleRequest(purpose=models.ResaleRequest.SALE).conflict_noun == (
        "resale certificate"
    )


def test_the_treasurer_reads_that_a_payment_was_the_closings(client, home):  # noqa: F811
    """#763: the page only said "Payment recorded."."""
    _charge(home, 123456, days_ago(1), period="2020-01")
    obj = _ask(home)
    _issue(obj, home["treasurer"])
    client.force_login(home["treasurer"])

    def record(reference: str) -> str:
        return client.post(
            reverse("lot_ledger_action", args=[home["lot"].pk, "payment"]),
            {
                "payoff": obj.pk,
                "amount_cents": "12.00",
                "received_on": timezone.localdate().isoformat(),
                "method": "check",
                "reference": reference,
                "account_id": obj.account_id,
            },
            follow=True,
        ).content.decode()

    words = "so its payoff page counts as paid"
    assert words in record("1228")
    second = record("1229")  # the page is paid: an ordinary payment
    assert "Payment recorded." in second and words not in second


def test_a_posting_day_saved_before_its_limit_counts_as_the_last_one(options):  # noqa: F811
    """#744: the 28th posts on March 1, when February may be closed."""
    from community.models import GoverningRule

    GoverningRule.objects.update_or_create(
        key="interest.posting_day", defaults={"value": "28", "citation": "Declaration 8 (QA)"}
    )
    assert interest.current_policy().posting_day == 27


def test_undoing_a_transfer_of_two_months_undoes_each_on_its_own_day(monkeypatch):
    """#744: the second month's part was taken back a month before it was paid."""
    rows = [
        SimpleNamespace(
            pk=n,
            kind=models.ReserveDueKind.SETTLED,
            posted_on=D(2027, month, 28),
            amount_cents=200_00,
            gl_entry_id=7,
        )
        for n, month in ((1, 1), (2, 2))
    ]
    found = mock.Mock()
    found.filter.return_value.order_by.return_value = rows
    monkeypatch.setattr(models.ReserveDue, "objects", found)
    monkeypatch.setattr(reserve_due, "_settlements_reversed", lambda: {7: D(2027, 1, 31)})
    items = reserve_due.journal_items(D(2027, 1, 1), D(2027, 12, 31))
    assert {(i[2], i[0]) for i in items if i[2].endswith("R")} == {
        ("RD1R", D(2027, 1, 31)),
        ("RD2R", D(2027, 2, 28)),
    }
