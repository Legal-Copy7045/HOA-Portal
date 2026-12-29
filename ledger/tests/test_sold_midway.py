"""A home sold while its owner is on a payment plan or with the attorney (D-SOLD-MIDWAY).
Fictional data only."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse

from community import services as community
from community.models import Account
from community.tests.factories import make_member, owned_lot
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import carried_stage, former_owners, payment_plans, services, statement_email
from ledger import collection_policy as cp
from ledger.models import EntryKind, LedgerEntry
from ledger.tests.test_former_owners import _consent, _kept
from ledger.tests.test_late_fee_auto import on_day, rule

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
D = datetime.date
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}


@pytest.fixture
def m():
    FeatureSetting.objects.update_or_create(key="payment_plans", defaults={"enabled": True})
    with on_day(2027, 1, 20):
        rule("dues.monthly_cents", 4000)
        rule("dues.due_day", 1)
        for k, v in (
            ("reminder", 15),
            ("first_notice", 30),
            ("second_notice", 60),
            ("final_notice", 90),
            ("refer", 120),
        ):
            rule(f"collections.{k}_days", v)
        rule("collections.notice_days", 10)
        board, second = make_member(board=True), make_member(board=True)
        lot = owned_lot()
        seller = make_member()
        community.transfer_lot(
            lot,
            new_owners=[seller.person],
            actor=board,
            transfer_date=D(2027, 1, 2),
            contribution=EXEMPT,
        )
        services.post_charge(
            lot=lot,
            kind=EntryKind.OTHER_CHARGE,
            amount_cents=60000,
            description="Old balance",
            actor=SYSTEM,
        )
        case = services.open_case(lot=lot, actor=board)
    return {
        "board": board,
        "second": second,
        "lot": lot,
        "seller": seller,
        "case": case,
        "buyer": make_member(),
    }


def _plan(m):
    with on_day(2027, 1, 20):
        rows = payment_plans.even_installments(60000, 6, D(2027, 2, 10))
        p = payment_plans.prepare(m["case"], installments=rows, actor=m["board"])
        payment_plans.approve(p, actor=m["second"])
    return p


def _sell(m, y, mo, d):
    community.transfer_lot(
        m["lot"],
        new_owners=[m["buyer"].person],
        transfer_date=D(y, mo, d),
        actor=m["board"],
        contribution=EXEMPT,
    )
    with system_access("t"):
        return Account.objects.get(lot=m["lot"], closed_on=D(y, mo, d))


def _pay(m, account, y, mo, d, cents):
    services.record_payment(
        lot=m["lot"],
        amount_cents=cents,
        received_on=D(y, mo, d),
        reference=f"{y}{mo}{d}",
        account_id=account.pk,
        actor=m["board"],
    )


def _kept_sale(m):
    p = _plan(m)
    with on_day(2027, 2, 10):
        services.record_payment(
            lot=m["lot"],
            amount_cents=10000,
            received_on=D(2027, 2, 10),
            reference="feb",
            actor=m["board"],
        )
    with on_day(2027, 2, 20):
        old = _sell(m, 2027, 2, 20)
        _consent(m["seller"].person)
        _kept(m["seller"].person)
    with on_day(2027, 3, 10):
        _pay(m, old, 2027, 3, 10, 10000)
    return p, old


def test_a_plan_the_seller_keeps_after_the_sale_gets_no_notice(m):
    p, old = _kept_sale(m)
    with on_day(2027, 3, 12):
        payment_plans.check_plans()
        assert payment_plans.status(p) == "active"
        assert payment_plans.kept_plan(m["lot"].pk, old.pk) is not None
        s = former_owners.standing(old)
        assert not s.due, (s.next_key, s.asked_cents)


def test_a_plan_the_seller_keeps_the_statement_says_what_is_due(m):
    _p, _old = _kept_sale(m)
    with on_day(2027, 4, 1):
        mail.outbox.clear()
        statement_email.send_monthly_statements(year=2027, month=4)
        got = [x for x in mail.outbox if m["seller"].email in x.to]
        assert got
        assert "$300.00 of this is in your payment plan and not due yet" not in got[0].body
        assert "$400.00 of this is in your payment plan and not due yet" in got[0].body


def test_a_seller_with_counsel_gets_nothing_from_the_portal(m):
    with on_day(2027, 1, 20):
        for a in ("send_reminder", "send_second_reminder"):
            services.COLLECTION.apply(m["case"], a, actor=m["board"])
        services.COLLECTION.apply(m["case"], "refer", actor=m["board"], note="t")
        _consent(m["seller"].person)
        _kept(m["seller"].person)
    with on_day(2027, 2, 20):
        old = _sell(m, 2027, 2, 20)
    with on_day(2027, 3, 1):
        s = former_owners.standing(old)
        mail.outbox.clear()
        statement_email.send_monthly_statements(year=2027, month=3)
        got = [x.subject for x in mail.outbox if m["seller"].email in x.to]
        assert not s.due and not got, (s.next_key, got)


def test_the_buyers_own_arrears_while_the_sellers_case_is_with_counsel(m):

    with on_day(2027, 1, 20):
        for a in ("send_reminder", "send_second_reminder"):
            services.COLLECTION.apply(m["case"], a, actor=m["board"])
        services.COLLECTION.apply(m["case"], "refer", actor=m["board"], note="t")
    with on_day(2027, 2, 20):
        _sell(m, 2027, 2, 20)
    for mo in (3, 4, 5):
        with on_day(2027, mo, 1):
            services.post_monthly_assessments(year=2027, month=mo, actor=SYSTEM)
    with on_day(2027, 5, 20):
        t = cp.timeline(m["lot"])
        assert t.past_due_cents == 12000
        assert "previous owners'" in t.status


def test_the_buyer_is_never_charged_or_shown_the_sellers_debt(m, client):
    p, old = _kept_sale(m)
    with on_day(2027, 3, 1):
        services.post_monthly_assessments(year=2027, month=3, actor=SYSTEM)
    with on_day(2027, 5, 30):  # April's installment missed: the plan ends
        payment_plans.check_plans()
        assert payment_plans.status(p) == "defaulted"
        with system_access("t"):
            new = Account.objects.get(lot=m["lot"], closed_on__isnull=True)
            assert set(LedgerEntry.objects.filter(account=new).values_list("kind", flat=True)) == {
                "assessment"
            }
        client.force_login(m["buyer"])
        for url in (
            reverse("my_account"),
            reverse("payment_plan_detail", args=[p.pk]),
            reverse("home"),
        ):
            r = client.get(url)
            body = r.content.decode()
            assert "Old balance" not in body and m["seller"].person.display_name not in body, url
        client.force_login(m["seller"])
        r = client.get(reverse("my_history"))
        assert r.status_code == 200
        s = former_owners.standing(old)
        assert s.due and s.balance_cents == 40000


def test_a_home_handed_to_the_attorney_by_the_previous_manager_stays_there(m):
    with on_day(2027, 1, 25):
        carried_stage.record(
            m["lot"],
            stage="attorney",
            last_notice_on=D(2027, 1, 5),
            citation="Old notice log (fictional)",
            actor=m["board"],
        )
        services.COLLECTION.apply(m["case"], "close", actor=m["board"], note="t")
    with on_day(2027, 6, 1):
        old = _sell(m, 2027, 6, 1)
    with on_day(2027, 6, 20):
        s = former_owners.standing(old)
        assert s.with_counsel and not s.due and not s.statement_due


def test_a_bank_payment_on_its_way_is_named_on_paper_and_not_asked_for(m, monkeypatch):
    with on_day(2027, 3, 1):
        old = _sell(m, 2027, 3, 1)
    monkeypatch.setattr(former_owners, "_processing", lambda account: 600_00)
    with on_day(2027, 4, 20):
        s = former_owners.standing(old)
        assert not s.due and s.asked_cents == 0
        note = former_owners._statement_args(old, D(2027, 4, 20), "Morgan Reed")["note"]
        assert "A bank payment of $600.00 is on its way" in note
        _subject, body = former_owners.statement_words(s, D(2027, 4, 20))
        assert "nothing to pay now" in body and "Please pay it" not in body


def test_a_kept_plan_whose_payment_is_on_its_way_asks_for_nothing(m, monkeypatch):
    _p, old = _kept_sale(m)
    with on_day(2027, 4, 2), system_access("t"):
        LedgerEntry.objects.create(
            lot=m["lot"],
            account=old,
            kind=EntryKind.LATE_FEE,
            amount_cents=1000,
            posted_on=D(2027, 4, 2),
            description="Late fee",
        )
    monkeypatch.setattr(former_owners, "_processing", lambda account: 100_00)
    with on_day(2027, 4, 10):
        s = former_owners.standing(old)
        assert s.later_cents == 310_00
        assert former_owners._what_to_do(s)[-1] == "There is nothing to pay now."
