"""Finance review usability quick fixes (0.55, U1-U15 effort S): one Post all
late fees button, "Not started" close checks before the books are set up,
unticked deposits, the live reconciliation difference, plain decision verbs on
board pages, "Charge" for owner charges, the tax card's next due date, percent
funded labelled, the 1099 card's link, the Home account's balance column and
My account's amount-due breakdown."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import accounting as acc
from ledger import services
from ledger.books import close
from ledger.models import EntryKind, LedgerEntry
from ledger.tests.test_books import OCT, OCT_END, _balance, _check, w  # noqa: F401

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


# --- U1: one "Post all" button; a waived home keeps its waiver --------------------------------


def test_late_fees_post_all_once_and_skip_the_waived_home(client, w, settings):  # noqa: F811
    settings.LEDGER_LATE_FEES_ENABLED = True
    for key, value in (
        ("late_fee.cents", "2500"),
        ("late_fee.grace_days", "10"),
        ("dues.monthly_cents", "15000"),
    ):
        community.set_rule(key=key, value=value, citation="t", actor=SYSTEM)
    services.post_monthly_assessments(year=2026, month=10, actor=SYSTEM)
    _balance(w["op"], OCT_END, 100000)
    _balance(w["rs"], OCT_END, 500000)
    client.force_login(w["board"])
    page = client.get(reverse("books_close") + f"?period={OCT}").content.decode()
    assert page.count('data-testid="post-late-fees"') == 1
    assert "Post all 2 late fees ($50.00)" in page
    assert "Post the month's late fees" not in page
    close.record_note(
        period=OCT,
        check_key="late_fees",
        item=f"lot:{w['lot_b'].pk}",
        reason="Hardship waiver",
        actor=w["board"],
    )
    page = client.get(reverse("books_close") + f"?period={OCT}").content.decode()
    assert "Post all 1 late fee ($25.00)" in page
    client.post(reverse("books_action"), {"action": "post_late_fees", "period": OCT})
    fees = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.LATE_FEE)
    assert list(fees.values_list("lot_id", flat=True)) == [w["lot"].pk]
    # The manager sees no Post all button (a board decision).
    client.force_login(w["manager"])
    page = client.get(reverse("books_close") + f"?period={OCT}").content.decode()
    assert 'data-testid="post-late-fees"' not in page


# --- U2: checks before the books are set up ------------------------------------------------------


def test_checks_read_not_started_until_the_books_are_set_up(client):
    board = make_member(board=True)
    ev = close.evaluate_month(OCT)
    assert _check(ev, "setup").open_items
    for key in ("bank_lines", "bank_balance", "reconciliation", "funds"):
        assert _check(ev, key).status == "pending", key
    assert ev.blocking  # the setup itself still blocks the close
    client.force_login(board)
    page = client.get(reverse("books_close") + f"?period={OCT}").content.decode()
    assert 'data-testid="status-reconciliation">Not started<' in page
    assert 'class="status tone-success" data-testid="status-reconciliation"' not in page
    assert "Not checked yet: set up the books first." in page and "Start the books" in page


def test_checks_are_ok_once_the_books_are_set_up(w):  # noqa: F811
    ev = close.evaluate_month(OCT)
    assert not _check(ev, "setup").open_items
    assert _check(ev, "funds").status == "pass"


# --- U4 and U5: deposits and the reconciliation ------------------------------------------------


@pytest.fixture
def money():
    board = make_member(board=True)
    community.set_rule(key="dues.monthly_cents", value="4500", citation="t", actor=board)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    manager = make_member(roles=[Role.MANAGER])
    return {"board": board, "lot": lot, "owner": owner, "manager": manager}


def _pay(m, cents):
    return services.record_payment(
        lot=m["lot"], amount_cents=cents, received_on=TODAY, actor=m["manager"]
    )


def test_payments_to_deposit_start_unticked_with_select_all(client, money):
    _pay(money, 1000)
    _pay(money, 2500)
    client.force_login(money["manager"])
    page = client.get(reverse("accounting")).content.decode()
    section = page.split("<h2>Payments to deposit</h2>")[1].split("</section>")[0]
    assert section.count('name="entries"') == 2 and " checked" not in section
    assert "data-tick-sum" in section and "data-tick-all" in section
    assert 'data-cents="1000"' in section and "data-tick-total" in section
    # Nothing ticked records nothing.
    client.post(reverse("accounting"), {"section": "deposit", "deposited_on": TODAY.isoformat()})
    from ledger.models import DepositBatch

    assert not DepositBatch.objects.exists()


def test_reconcile_difference_is_shown_before_recording(client, money):
    acc.save_setup(
        gl_accounts="",
        opening_cash_cents=1_000_000,
        opening_cash_on=TODAY - datetime.timedelta(days=30),
        actor=money["board"],
    )
    batch = acc.create_deposit(
        entry_ids=[_pay(money, 5000).pk], deposited_on=TODAY, actor=money["manager"]
    )
    url = reverse("reconcile") + f"?date={TODAY.isoformat()}"
    client.force_login(money["manager"])
    page = client.get(url).content.decode()
    assert 'placeholder="12500.00"' not in page
    assert "data-reconcile" in page and f'data-book="{1_005_000}"' in page
    assert f'data-cents="{batch.total_cents}" data-side="in"' in page
    # Without script: Check the difference works it out and records nothing.
    from ledger.models import BankReconciliation

    data = {"statement_date": TODAY.isoformat(), "statement_balance": "10000.00", "check": "1"}
    page = client.post(url, data).content.decode()
    assert "Difference: <strong data-difference>$0.00</strong>" in page  # deposit in transit
    assert not BankReconciliation.objects.exists()
    page = client.post(url, {**data, "deposits": [batch.pk]}).content.decode()
    assert "-$50.00" in page and "does not balance yet" in page
    assert f'value="{batch.pk}" data-cents="{batch.total_cents}" data-side="in" checked' in page
    assert (
        acc.preview_difference(
            statement_date=TODAY, statement_balance_cents=1_005_000, cleared_deposit_ids=[batch.pk]
        )
        == 0
    )


def test_reconcile_opens_on_the_last_full_month(client, money):
    client.force_login(money["manager"])
    page = client.get(reverse("reconcile")).content.decode()
    last = TODAY.replace(day=1) - datetime.timedelta(days=1)
    assert f'value="{last.isoformat()}"' in page and "data-reconcile" in page


def test_app_js_adds_up_ticks_and_the_difference():
    from pathlib import Path

    from django.conf import settings

    js = (Path(settings.BASE_DIR) / "static" / "js" / "app.js").read_text()
    assert "[data-tick-sum]" in js and "form[data-reconcile]" in js


# --- U7: plain verbs on board pages ------------------------------------------------------------


def test_decision_buttons_on_a_board_page_keep_the_plain_verb(rf, money):
    from django.template import Context, Template

    tpl = Template('{% load portal %}{% for_board "Void" %}')
    board = money["board"]
    assert tpl.render(Context({"user": board})) == "Void for the board"
    assert tpl.render(Context({"user": board, "nav": {"board_page": True}})) == "Void"
    assert (
        tpl.render(Context({"user": board, "nav": {"board_page": True}, "own_matter": True}))
        == "Void for the board"
    )


def test_deposit_void_button_on_accounting_says_void(client, money):
    acc.create_deposit(entry_ids=[_pay(money, 900).pk], deposited_on=TODAY, actor=money["board"])
    client.force_login(money["board"])
    page = client.get(reverse("accounting")).content.decode()
    assert ">Void</button>" in page and "Void for the board" not in page
    assert "You&#x27;re acting for the association." in page or "You're acting" in page


# --- U8: owner charges are "Charge", never "Invoice" -----------------------------------------


def test_owner_charges_are_called_charge(client, money):
    services.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=SYSTEM)
    client.force_login(money["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert f"Charge {TODAY.year}-" in page and f"Invoice {TODAY.year}-" not in page
    client.force_login(money["board"])
    page = client.get(reverse("lot_ledger", args=[money["lot"].pk])).content.decode()
    assert f"Charge {TODAY.year}-" in page and f"Invoice {TODAY.year}-" not in page


# --- U10: the Home account ---------------------------------------------------------------------


def test_home_account_has_one_payment_control_and_a_balance_column(client, money):
    services.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=SYSTEM)
    _pay(money, 1000)
    client.force_login(money["manager"])
    page = client.get(reverse("lot_ledger", args=[money["lot"].pk])).content.decode()
    assert page.count("Record payments</a>") == 1 and 'data-testid="several-homes"' in page
    assert '<th class="num">Balance</th>' in page
    assert '<td class="num" data-label="Balance">$35.00</td>' in page  # 45.00 - 10.00
    assert '<td class="num" data-label="Balance">$45.00</td>' in page


# --- U12: the tax card ---------------------------------------------------------------------------


def test_tax_card_never_shows_a_passed_due_date(money):
    from ledger import finance_overview as fo
    from ledger.books import tax
    from operations.models import ComplianceItem

    ctx = SimpleNamespace(today=datetime.date(2026, 11, 30))
    text = fo._tax(ctx)
    due = datetime.datetime.strptime(text.split(" due ")[1].rstrip("."), "%b %d, %Y").date()
    assert due >= ctx.today
    item = ComplianceItem.objects.create(
        title=tax.DEADLINES[0][0],
        category="tax",
        due_on=datetime.date(2026, 4, 15),
        recurrence="annual",
    )
    assert fo._tax(ctx) == "Form 1120-H was due Apr 15, 2026: not marked filed."
    ComplianceItem.objects.filter(pk=item.pk).update(
        due_on=datetime.date(2027, 4, 15), last_done_on=datetime.date(2026, 4, 10)
    )
    assert fo._tax(ctx) == "Form 1120-H filed Apr 10, 2026; next due Apr 15, 2027."


# --- U13: what the amount due is made of --------------------------------------------------------


def _charge(kind, cents):
    return SimpleNamespace(entry=SimpleNamespace(kind=kind), open_cents=cents)


def test_due_breakdown_names_each_kind():
    parts = [_charge(EntryKind.INTEREST, 638), _charge(EntryKind.SPECIAL_ASSESSMENT, 30000)]
    got = services.due_breakdown(parts, 30638)
    assert got["text"] == "$306.38 = $300.00 special assessment installments + $6.38 interest"
    assert got["terms_paid"]
    assert services.due_breakdown([_charge(EntryKind.ASSESSMENT, 4500)], 4500) is None
    assert services.due_breakdown(parts, 20000) is None  # a credit not yet used


def test_my_account_says_what_the_amount_due_is(client, money):
    services.post_monthly_assessments(year=TODAY.year, month=TODAY.month, actor=SYSTEM)
    services.post_charge(
        lot=money["lot"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=1000,
        description="Key",
        actor=money["board"],
    )
    client.force_login(money["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert "$55.00 = $45.00 assessments + $10.00 other charges." in page


# --- U14 and U15 ---------------------------------------------------------------------------------


def test_accounting_1099_card_links_to_the_tax_worksheet(client, money):
    client.force_login(money["board"])
    page = client.get(reverse("accounting")).content.decode()
    assert 'data-testid="tax-1099-link"' in page and reverse("tax_worksheet") + "#form-1099" in page
    client.force_login(money["manager"])  # no tax.view: the worksheet stays here
    page = client.get(reverse("accounting")).content.decode()
    assert 'data-testid="tax-1099-link"' not in page and "No vendor payments that year." in page
    assert "corporations are generally exempt" not in page


def test_percent_funded_is_labelled():
    from pathlib import Path

    from django.conf import settings

    base = Path(settings.BASE_DIR) / "templates" / "ledger"
    assert "Percent funded at adoption" in (base / "_owner_budget_body.html").read_text()
    assert "% funded today (" in (base / "_owner_finance_body.html").read_text()
