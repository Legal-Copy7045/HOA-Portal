"""Leftover fixes in the books, each named by the issue it closes. Fictional data only."""

import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import ContactProfile
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import (
    collection_auto,
    finance_overview,
    former_owners,
    interest,
    letters,
    money,
    payment_plans,
    services,
)
from ledger.models import EntryKind, LedgerEntry
from ledger.tests.test_finance_gaps import _arrears, _plan
from ledger.tests.test_finance_gaps import _sell as _sell_case
from ledger.tests.test_finance_gaps import w as gaps  # noqa: F401 (fixture)
from ledger.tests.test_finance_options import _interest_setup
from ledger.tests.test_finance_options import w as options  # noqa: F401 (fixture)
from ledger.tests.test_fixmoney import _accounts, _charge, _pay, _person, _sell, ago
from ledger.tests.test_fixmoney import w as sale  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
D = datetime.date


@pytest.mark.parametrize(
    ("first", "dates"),
    [
        (D(2027, 1, 31), [D(2027, 1, 31), D(2027, 2, 28), D(2027, 3, 31)]),
        (D(2027, 11, 30), [D(2027, 11, 30), D(2027, 12, 30), D(2028, 1, 30)]),
        (D(2027, 3, 5), [D(2027, 3, 5), D(2027, 4, 5), D(2027, 5, 5)]),
    ],
)
def test_installments_keep_the_day_of_the_month(first, dates):
    """#395: one from the 31st fell on the 28th of every later month."""
    from ledger.finance_gaps_views import _add_months

    assert [day for day, _c in payment_plans.even_installments(300_00, 3, first)] == dates
    assert [_add_months(first, n) for n in range(3)] == dates


@pytest.mark.parametrize(
    ("before", "now", "same"),
    [
        ("3 homes have no email", "4 homes have no email", True),
        ("3 homes have no email", "The board turned it off", False),
        ("", "2 homes", False),
    ],
)
def test_a_stop_that_only_counts_differently_is_not_news(before, now, same):
    assert collection_auto._same_reason(before, now) is same


def test_a_plan_letter_goes_to_the_account_it_is_on(gaps):  # noqa: F811
    """#394: after a sale it named the buyers and their mailbox."""
    case = _arrears(gaps)
    plan = _plan(gaps, case)
    lot = gaps["lots"][0]
    seller = gaps["owners"][0].person
    number = plan.account.number
    assert letters._plan_recipients(plan) == letters._recipients(lot)
    buyer = _sell_case(lot, case=case)
    plan.refresh_from_db()
    names, salutation, _address, account = letters._plan_recipients(plan)
    assert seller.display_name in names and salutation == seller.display_name
    assert buyer.person.display_name not in names and account == number


def test_owed_to_us_counts_each_account_on_its_own(sale):  # noqa: F811
    """#395: the sellers' credit hid what the buyers owe on the same home."""
    _pay(sale, 100_00, ago(20), "seller")
    _sell(sale, ago(10))
    _charge(sale, 60_00, ago(5))
    by_account = sorted(cents for _lot, cents in services.balances_by_account())
    assert by_account == [-100_00, 60_00]
    assert services.balance(sale["lot"].pk) == -40_00
    card = finance_overview._owed_to_us(
        finance_overview._Context(SimpleNamespace(user=sale["board"]))
    )
    assert "$60.00" in str(card) and "$100.00" in str(card)


def test_an_entry_moved_to_another_account_stays_out_of_a_closed_month(
    sale,  # noqa: F811
    monkeypatch,
):
    from ledger.books import periods

    entry = _pay(sale, 50_00, ago(60), "moved")
    _sell(sale, ago(20))
    old, new = _accounts(sale["lot"])
    today = timezone.localdate()
    monkeypatch.setattr(periods, "open_date", lambda day: today)
    current = entry.account
    services.reassign_entry(
        entry,
        account_id=(old if current == new else new).pk,
        reason="wrong side",
        actor=sale["board"],
    )
    with system_access("t"):
        added = LedgerEntry.objects.filter(lot=sale["lot"], pk__gt=entry.pk)
        assert added.count() == 2 and {e.posted_on for e in added} == {today}


def test_a_former_owner_whose_login_is_off_gets_no_emailed_notice(sale):  # noqa: F811
    """#394: the notice named an address the portal no longer sends to."""
    seller = _person(sale["owner"])
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=seller, defaults={"electronic_notice_consent": True}
        )
    _charge(sale, 50_00, ago(40))
    _sell(sale, ago(10))
    assert former_owners.notice_emails(seller) == [sale["owner"].email]
    sale["owner"].is_active = False
    sale["owner"].save(update_fields=["is_active"])
    assert former_owners.notice_emails(seller) == []


def test_a_former_owner_reads_one_way_to_pay(sale, monkeypatch):  # noqa: F811
    """0.204.0 review: with online payments on, the letter said to contact the board and
    the statement enclosed with it gave the address for checks."""
    from community import transfer_flow
    from payments import services as payments

    monkeypatch.setattr(payments, "online_payments_enabled", lambda *a: True)
    for words in (
        former_owners.pay_lines()[0],
        transfer_flow._balance_words(120_00, ago(1), has_login=None),
    ):
        assert "by check payable to" in words
    community.set_rule(key="payments.accept_checks", value="no", citation="", actor=SYSTEM)
    assert "contact the board" in former_owners.pay_lines()[0]
    assert "contact the board" in transfer_flow._balance_words(120_00, ago(1), has_login=None)


@pytest.mark.parametrize(("sold", "former"), [(ago(-20), False), (ago(1), True)])
def test_only_a_sale_that_took_place_makes_a_former_owners_statement(
    sale,  # noqa: F811
    monkeypatch,
    sold,
    former,
):
    """0.204.0: a seller whose sale is planned for later still pays as an owner."""
    from ledger import period_statements

    _sell(sale, sold)
    seen = {}
    monkeypatch.setattr(letters, "period_statement_pdf", lambda **kw: seen.update(kw) or b"")
    period = period_statements.Period(ago(30), ago(2), "Last month")
    account = _accounts(sale["lot"])[0]
    period_statements.pdf(lot=sale["lot"], account=account, name="Morgan", period=period)
    assert seen["former"] is former


def test_interest_waits_for_the_end_of_the_posting_day(options, client, monkeypatch):  # noqa: F811
    """#744: a payment sent later that day still counts as in time."""
    _interest_setup()
    today = D(2027, 5, 27)
    monkeypatch.setattr(timezone, "localdate", lambda *a, **k: today)
    community.set_rule(
        key="interest.posting_day", value="27", citation="Declaration 8 (QA)", actor=SYSTEM
    )
    with pytest.raises(interest.InterestError, match="from tomorrow"):
        interest.post_interest(year=2027, month=5, actor=options["board"])
    client.force_login(options["board"])  # the page offers no button it would refuse
    page = client.get(reverse("interest")).content.decode()
    assert "posts on May 28" in page and 'name="do" value="post"' not in page


@pytest.mark.parametrize(
    ("key", "value"),
    [("dues.due_day", "29"), ("dues.due_day", "0"), ("interest.posting_day", "28")],
)
def test_a_day_some_months_do_not_have_is_refused(key, value):
    with pytest.raises(community.CommunityError):
        community.set_rule(key=key, value=value, citation="Declaration 8 (QA)", actor=SYSTEM)


def test_a_period_puts_a_reversal_with_what_it_reverses(sale):  # noqa: F811
    entry = _charge(sale, 50_00, ago(3))
    _charge(sale, 20_00, ago(3), "Key")
    services.reverse_entry(entry, reason="Charged in error", actor=sale["board"])
    statement = services.owner_statement(sale["lot"].pk, None)
    totals = dict(letters.period_totals(statement))
    assert sorted(totals.values()) == [20_00]


def test_resale_reads_assessments_by_their_real_kinds():
    from ledger import resale

    assert set(resale.ASSESSMENT_KINDS) == {EntryKind.ASSESSMENT, EntryKind.SPECIAL_ASSESSMENT}
    assert set(resale.ASSESSMENT_KINDS) <= set(EntryKind.values)


def test_the_budget_in_words_keeps_the_reserve_apart():
    """#395: money set aside was listed, and added up, as spending."""
    from ledger.models import Budget, BudgetLine, LineRole

    with system_access("t"):
        budget = Budget.objects.create(fiscal_year=2031)
        for kind, name, cents, role in (
            ("income", "Dues", 900_00, ""),
            ("expense", "Lawn", 600_00, ""),
            ("expense", "Put by", 300_00, LineRole.values[0] or LineRole.values[-1]),
        ):
            BudgetLine.objects.create(
                budget=budget, kind=kind, name=name, annual_cents=cents, role=role
            )
        rows = [text for _style, text in money.budget_paragraphs(budget)]
    total = {r.split("$")[0].strip(" ."): r for r in rows if "Total" in r}
    assert "600.00" in next(r for k, r in total.items() if "expenses" in k)
    assert "300.00" in next(r for k, r in total.items() if "set aside" in k)
