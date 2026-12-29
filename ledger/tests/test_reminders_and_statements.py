"""What statement emails and friendly reminders ask for (D-PRACTICE-YEAR, #653): never
money already on its way, paid automatically or agreed in a payment plan; and an owner
without a login who chose email gets the reminder. Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core import mail
from django.utils import timezone

from community.models import ContactProfile, Ownership
from community.tests.factories import PersonFactory
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting, payment_plans, services, statement_email
from ledger import collection_policy as cp
from ledger.models import CourtesyReminder, EntryKind, LedgerEntry
from ledger.tests.test_collection_auto import owe, rule
from ledger.tests.test_finance_options import w  # noqa: F401  (fixture)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 6, 20)
TODAY = timezone.localdate


@pytest.fixture
def h(w):  # noqa: F811
    from community.models import Account

    rule("collections.courtesy_reminder_day", 10)
    lot = w["lot_b"]
    owed = services.balance(lot.pk)
    if owed <= 0:
        owe(lot, days=40, cents=9000 - owed)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    return {**w, "lot": lot, "account": account, "owed": services.balance(lot.pk)}


def _line(h):
    return statement_email.month_line(h["account"], year=TODAY().year, month=TODAY().month)


def _asks(h):
    return cp.reminder_asks(h["lot"].pk, TODAY())


def _money(cents):
    from core.money import format_cents

    return format_cents(cents)


def _on_the_way(monkeypatch, h, cents):
    from payments import bank_status

    monkeypatch.setattr(bank_status, "all_processing_cents", lambda lot_id: cents)
    monkeypatch.setattr(bank_status, "all_on_the_way", lambda lot_id: [(cents, [])])


def test_plain_debt_is_asked_for(h):
    line = _line(h)
    assert (line.due_cents, line.to_pay_cents, line.on_the_way) == (h["owed"], h["owed"], False)
    assert line.text == f"Please pay {_money(h['owed'])} now."  # the due day has passed
    assert _asks(h) == h["owed"]


def test_a_payment_on_its_way_is_not_asked_for_again(h, monkeypatch):
    _on_the_way(monkeypatch, h, h["owed"])
    line = _line(h)
    assert line.text == f"Your payment of {_money(h['owed'])} is on its way. Nothing to do."
    assert (line.to_pay_cents, line.on_the_way) == (0, True)
    assert _asks(h) == 0


def test_only_the_rest_is_asked_for_when_part_is_on_its_way(h, monkeypatch):
    _on_the_way(monkeypatch, h, 1000)
    line = _line(h)
    assert line.to_pay_cents == h["owed"] - 1000
    assert "A payment of $10.00 is on its way. Please pay the other" in line.text
    assert _asks(h) == h["owed"] - 1000


def _plan(h, first):
    case = services.open_case(lot=h["lot"], actor=h["board"])
    _charges, total, _account = payment_plans.covered_charges(case)
    plan = payment_plans.prepare(
        case, installments=payment_plans.even_installments(total, 3, first), actor=h["board"]
    )
    payment_plans.approve(plan, actor=h["board2"])
    return plan, total


def test_a_kept_payment_plan_is_not_asked_for_in_full(h):
    first = TODAY() + datetime.timedelta(days=10)
    _plan(h, first)
    line = _line(h)
    assert (line.due_cents, line.to_pay_cents) == (0, 0)
    assert line.text.startswith("Nothing is due now. Your next payment plan installment of ")
    assert "$30.00 is due June 30, 2026" in line.text  # the installment, not the debt
    assert _asks(h) == 0
    # A new charge outside the plan is asked for as usual.
    owe(h["lot"], days=20, cents=4000)
    assert _line(h).to_pay_cents == 4000 and _asks(h) == 4000


def test_the_statements_pay_link_opens_the_amount_it_asks_for(h, monkeypatch):
    import ledger.views  # noqa: F401  (first: it keeps the name it finds at import)

    monkeypatch.setattr("payments.services.online_payments_enabled", lambda: True)
    monkeypatch.setattr("ledger.go_live.before_first_charge", lambda: None)
    assert statement_email._pay_url(h["account"], h["owed"]).endswith("?all=1")
    part = statement_email._pay_url(h["account"], 4000)
    assert "&amount=40.00" in part and f"home={h['lot'].pk}" in part


def test_a_plan_with_a_missed_installment_is_asked_for_in_full(h):
    import time_machine

    first = TODAY() + datetime.timedelta(days=10)
    _plan(h, first)
    late = datetime.datetime.combine(first + datetime.timedelta(days=60), datetime.time(12))
    with time_machine.travel(timezone.make_aware(late), tick=False):
        assert _line(h).to_pay_cents == h["owed"]
        assert _asks(h) == h["owed"]


def test_a_reminder_never_follows_a_formal_notice_for_the_same_debt(h):
    with system_access("t"):
        case = services.open_case(lot=h["lot"], actor=h["board"])
    with mock.patch.object(cp, "_letters", return_value={"first": TODAY()}):
        assert _asks(h) == 0
    with mock.patch.object(
        cp, "_letters", return_value={"first": TODAY() - datetime.timedelta(days=300)}
    ):
        assert _asks(h) == h["owed"]  # debt from after that notice
    assert case is not None


def test_a_failed_automatic_payment_about_to_be_tried_again_is_left_out(h):
    from payments import autopay

    with mock.patch.object(autopay, "retry_pays", return_value=h["owed"]):
        assert _asks(h) == 0
    with mock.patch.object(autopay, "retry_pays", return_value=1000):
        assert _asks(h) == h["owed"] - 1000


def test_a_reminder_a_person_sends_leaves_out_money_on_its_way(h, monkeypatch):
    _paper_or_email(h, email=True)
    _on_the_way(monkeypatch, h, h["owed"])
    with pytest.raises(cp.CollectionPolicyError, match="on its way covers"):
        cp.send_reminder(h["lot"], actor=h["board"])
    _on_the_way(monkeypatch, h, 1000)
    mail.outbox = []
    cp.send_reminder(h["lot"], actor=h["board"])
    assert _money(h["owed"] - 1000) in mail.outbox[0].subject


def _sent_now(h, code_lines=()):
    from ledger import statement_send

    p = SimpleNamespace(
        lot=h["lot"],
        account=h["account"],
        period=statement_send.CURRENT,
        period_label="",
        as_of=TODAY(),
    )
    return statement_send._email_body(p, code_lines=code_lines)


def test_a_statement_sent_by_hand_says_the_same(h, monkeypatch):
    assert f"Amount due now: {_money(h['owed'])}\nPlease pay" in _sent_now(h)
    _on_the_way(monkeypatch, h, 1000)
    assert "A payment of $10.00 is on its way. Please pay the other" in _sent_now(h)


def test_a_kept_plan_reads_the_same_by_hand_and_on_paper(h):
    from ledger import letters

    _plan(h, TODAY() + datetime.timedelta(days=10))
    body = _sent_now(h)
    assert "Amount due now: $0.00\nNothing is due now." in body
    with system_access("t"):
        paras, _due = letters.statement_paragraphs(h["lot"])
    text = " ".join(str(p) for p in paras)
    assert "is in your payment plan and not due yet" in text and "June 30, 2026" in text
    assert "Please pay as soon as you can" not in text


def test_a_login_with_no_way_in_yet_reads_what_somebody_without_one_reads(h):
    from payments import pay_codes

    with mock.patch.object(pay_codes, "signed_up", return_value=set()):
        logins, others = cp._reminder_recipients(h["lot"])
    assert not logins and others


def _paper_or_email(h, *, email: bool):
    """The home's only owner today has no login."""
    with system_access("t"):
        Ownership.objects.filter(lot=h["lot"]).update(
            person=(person := PersonFactory(email="casey@example.test"))
        )
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={"electronic_notice_consent": email, "consent_changed_at": timezone.now()},
        )
    return person


def test_an_owner_without_a_login_who_chose_email_gets_the_reminder(h):
    _paper_or_email(h, email=True)
    mail.outbox = []
    accounting.send_courtesy_reminders(today=TODAY())
    (message,) = [m for m in mail.outbox if m.to == ["casey@example.test"]]
    assert _money(h["owed"]) in message.body
    from django.urls import reverse

    assert reverse("my_account") not in message.body  # no page behind a sign-in
    with system_access("t"):
        assert CourtesyReminder.objects.filter(lot=h["lot"]).count() == 1
    accounting.send_courtesy_reminders(today=TODAY())
    assert len([m for m in mail.outbox if m.to == ["casey@example.test"]]) == 1


def test_an_owner_who_chose_paper_gets_no_email(h):
    _paper_or_email(h, email=False)
    mail.outbox = []
    accounting.send_courtesy_reminders(today=TODAY())
    assert not [m for m in mail.outbox if m.to == ["casey@example.test"]]
    assert cp.reminder_emails(h["lot"]) == []


def test_the_reminder_never_carries_a_pay_code(h):
    """D-PAY-CODE: only a statement does."""
    FeatureSetting.objects.update_or_create(key="statement_pay_codes", defaults={"enabled": True})
    from payments import pay_codes

    _paper_or_email(h, email=True)
    lines = ["Pay online, no sign-in needed:", "https://portal.example.test/pay/code/X", ""]
    mail.outbox = []
    with mock.patch.object(pay_codes, "email_lines", return_value=lines):
        accounting.send_courtesy_reminders(today=TODAY())
    (message,) = [m for m in mail.outbox if m.to == ["casey@example.test"]]
    assert lines[1] not in message.body and "pay code" not in message.body.lower()


def test_the_amount_line_of_the_email_matches(h, monkeypatch):
    v = {
        "year": TODAY().year,
        "month": TODAY().month,
        "term": statement_email.charge_term(),
        "may_pay": True,
        "pay_url": "/pay/",
    }
    body = statement_email._body(h["account"], line=_line(h), **v)
    assert f"Amount due now: {_money(h['owed'])}\n" in body
    _on_the_way(monkeypatch, h, h["owed"])
    body = statement_email._body(h["account"], line=_line(h), **v)
    assert f"Amount due now: {_money(h['owed'])} (payment on its way)" in body
    assert "/pay/" not in body  # nothing left to pay


def test_a_charge_that_is_not_past_due_gets_no_reminder(h):
    services.record_payment(
        lot=h["lot"],
        amount_cents=h["owed"],
        received_on=TODAY(),
        reference="77",
        actor=h["board"],
    )
    services.post_charge(
        lot=h["lot"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=5000,
        description="New today",
        posted_on=TODAY(),
        actor=SYSTEM,
    )
    assert _asks(h) == 0


# --- Points from the release review (0.189.7) ----------------------------------------------


def test_the_line_names_the_due_day_only_while_it_is_to_come(h):
    import time_machine

    day = statement_email.due_date(TODAY().year, TODAY().month)
    for on, words in ((day, f" by {day:%B} {day.day}, {day.year}."), (TODAY(), " now.")):
        noon = timezone.make_aware(datetime.datetime.combine(on, datetime.time(12)))
        with time_machine.travel(noon, tick=False):
            assert _line(h).text.endswith(words)


def test_a_new_charge_is_asked_for_beside_a_plan_that_had_a_notice(h):
    """The plan's own charges had the notice; the new one is later debt."""
    _plan(h, TODAY() + datetime.timedelta(days=10))
    owe(h["lot"], days=5, cents=4000)
    noticed = {"first": TODAY() - datetime.timedelta(days=8)}
    with mock.patch.object(cp, "_letters", return_value=noticed):
        assert _asks(h) == 4000


def test_a_plan_and_a_new_charge_on_paper_speak_only_of_the_new_charge_as_late(h):
    from ledger import letters

    _plan(h, TODAY() + datetime.timedelta(days=10))
    owe(h["lot"], days=5, cents=4000)
    with system_access("t"):
        plan = payment_plans.kept_plan(h["lot"].pk, h["account"].pk, TODAY())
        old = min(
            LedgerEntry.objects.filter(pk__in=plan.charge_ids).values_list("posted_on", flat=True)
        )
        paras, _due = letters.statement_paragraphs(h["lot"])
    top = " ".join(str(p) for p in paras[: [p[0] for p in paras].index("box_end")])
    assert "is in your payment plan and not due yet" in top
    assert f"{old:%B} {old.day}, {old.year}" not in top


def test_the_resale_certificates_copy_never_speaks_of_the_sellers_plan(h):
    """It goes to the buyer: the amount is the whole amount, without the seller's plan."""
    from ledger import letters

    _plan(h, TODAY() + datetime.timedelta(days=10))
    with system_access("t"):
        paras, _due = letters.statement_paragraphs(h["lot"], mode=letters.FOR_RESALE_CERTIFICATE)
    text = " ".join(str(p) for p in paras)
    assert "payment plan" not in text and "installment" not in text
    assert f"Amount due: {_money(h['owed'])}" in text


def test_a_payment_for_a_held_opening_balance_takes_nothing_off(h, monkeypatch):
    """A payment on its way for debt held at go-live isn't for the later charge."""
    from ledger import go_live
    from payments import bank_status

    _paper_or_email(h, email=True)
    with system_access("t"):
        held = list(LedgerEntry.objects.filter(lot=h["lot"]).values_list("pk", flat=True))
    owe(h["lot"], days=5, cents=4000)
    monkeypatch.setattr(go_live, "held_before", lambda today: TODAY() - datetime.timedelta(days=8))
    monkeypatch.setattr(go_live, "amount_to_ask", lambda *a, **kw: 4000)
    monkeypatch.setattr(bank_status, "all_on_the_way", lambda lot_id: [(h["owed"], held)])
    assert _asks(h) == 4000
    mail.outbox = []
    cp.send_reminder(h["lot"], actor=h["board"])
    assert "$40.00" in mail.outbox[0].subject


def test_the_last_installment_in_its_grace_days_is_not_past_due_on_paper(h):
    from ledger import letters

    plan, total = _plan(h, TODAY() + datetime.timedelta(days=10))
    with system_access("t"):
        last = plan.installments.order_by("-number").first()
    before = total - last.amount_cents
    services.record_payment(
        lot=h["lot"], amount_cents=before, received_on=TODAY(), actor=h["board"]
    )
    with system_access("t"):
        paras, _due = letters.statement_paragraphs(h["lot"], as_of=last.due_on)
    text = " ".join(str(p) for p in paras)
    assert f"{_money(last.amount_cents)} of this is the last installment of your payment" in text
    for words in ("Past due since", "currently past due", "Pay by:"):
        assert words not in text


def test_a_month_an_automatic_payment_is_about_to_charge_is_left_out(h):
    from payments import autopay

    with mock.patch.object(autopay, "posted_late_pays", return_value=1000):
        assert _asks(h) == h["owed"] - 1000


# --- Points from CodeRabbit's review (0.189.7) ---------------------------------------------


def test_a_payment_on_its_way_pays_a_new_charge_before_a_later_installment(h, monkeypatch):
    """D-PLAN-KEPT: money pays what is due now first, also when it goes to the plan's charges."""
    from payments import bank_status

    plan, _total = _plan(h, TODAY() + datetime.timedelta(days=10))
    owe(h["lot"], days=5, cents=4000)
    monkeypatch.setattr(bank_status, "all_processing_cents", lambda lot_id: 3000)
    ids = [int(pk) for pk in plan.charge_ids]
    monkeypatch.setattr(bank_status, "all_on_the_way", lambda lot_id: [(3000, ids)])
    line = _line(h)
    assert (line.due_cents, line.to_pay_cents) == (4000, 1000)


def test_an_automatic_payment_of_a_plans_charge_pays_a_new_fee_first(h, monkeypatch):
    """D-PLAN-KEPT: what is due now first, then the later installments."""
    from payments import autopay

    plan, total = _plan(h, TODAY() + datetime.timedelta(days=10))
    owe(h["lot"], days=5, cents=1000)
    paid = 2000  # of the plan's money, by the next automatic payment
    left = total + 1000 - paid
    pays = {int(plan.charge_ids[0]): paid}
    monkeypatch.setattr(autopay, "statement_line", lambda account: ("Paid automatically.", left))
    monkeypatch.setattr(autopay, "shortfall", lambda lot_id: {"pays": pays})
    assert _line(h).to_pay_cents == 0


def test_an_installment_already_on_its_way_is_not_announced_as_the_next_one(h, monkeypatch):
    from ledger import payment_plans

    plan, total = _plan(h, TODAY() + datetime.timedelta(days=10))
    first = payment_plans.schedule(plan)[0]["cumulative_cents"]
    assert payment_plans.not_due_yet(plan)[1]["cumulative_cents"] == first
    later, nxt = payment_plans.not_due_yet(plan, coming=first)
    assert later == total - first
    assert nxt is None or nxt["cumulative_cents"] > first


def test_what_a_newer_fee_took_of_an_installment_waits_for_the_plans_end(h):
    """D-LAW-ORDER: the installment was paid in full, so nothing more is asked for now."""
    plan, total = _plan(h, TODAY())
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=h["lot"],
            account_id=h["account"].pk,
            kind=EntryKind.LATE_FEE,
            amount_cents=1000,
            posted_on=TODAY(),
            description="Late fee (test)",
        )
    first = payment_plans.schedule(plan)[0]["cumulative_cents"]
    services.record_payment(lot=h["lot"], amount_cents=first, received_on=TODAY(), actor=h["board"])
    later, nxt = payment_plans.not_due_yet(plan)
    assert later == total - first + 1000 and nxt["installment"].number == 2
    line = _line(h)
    assert (line.due_cents, line.to_pay_cents) == (0, 0)


def test_credit_kept_for_a_refund_is_not_asked_for(h, monkeypatch):
    """The balance counts it (D-REFUND-HOLD), so the reminder asks for no more than that."""
    services.record_payment(
        lot=h["lot"], amount_cents=h["owed"] + 5000, received_on=TODAY(), actor=h["board"]
    )
    monkeypatch.setattr(
        "payments.services.approved_refunds_by_account", lambda lot_id: {h["account"].pk: 3000}
    )
    owe(h["lot"], days=5, cents=9000)
    assert sum(c for c, _on in cp._late_charges(h["lot"].pk, TODAY()).values()) == 7000
    assert _asks(h) == services.balance(h["lot"].pk) == 4000
