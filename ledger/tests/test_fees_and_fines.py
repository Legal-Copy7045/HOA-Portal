"""Fees and fines (D-FEES, owner 2026-12-17): every owner charge in one
schedule (board page, owners' read-only page, resale certificate item 3),
and each fee booked by the most appropriate practice: the returned-check fee
in its own income account (closed months keep the old one), each fee its own
budget line if the board wants one, interest on fees only with a citation."""

from __future__ import annotations

import datetime
import importlib

import pytest
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import fee_schedule, resale
from ledger import returned_checks as rc
from ledger import services as ledger
from ledger.books import statements
from ledger.models import EntryKind, IncomeSource, LedgerEntry
from ledger.models_collect import ReturnedCheck
from ledger.tests.test_finance_fix2 import (  # noqa: F401  (the books world fixture)
    NOV,
    _accounts_in,
    _closed_october,
    w,
)

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2026-07 (test)"
RETURNED = "4120 Returned check fees"
OTHER = "4910 Other owner charges"


def _set(key, value, board, citation=CITE):
    community.set_rule(key=key, value=value, citation=citation, actor=board)


@pytest.fixture
def homes():
    board = make_member(board=True)
    lot = LotFactory(street_address="1 Fee Lane")
    owner = make_member(lots=[lot], email="owner-fees@example.test")
    manager = make_member(roles=[Role.MANAGER])
    return {"board": board, "lot": lot, "owner": owner, "manager": manager}


def _bounced(lot, manager, board):
    """A paid charge, its check returned with the fee (posted today)."""
    _set("collections.returned_check_fee_cents", "3500", board)
    ledger.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=15000,
        description="Gate repair (test)",
        posted_on=timezone.localdate() - datetime.timedelta(days=20),
        actor=SYSTEM,
    )
    payment = ledger.record_payment(
        lot=lot,
        amount_cents=15000,
        received_on=timezone.localdate() - datetime.timedelta(days=5),
        method="check",
        reference="1042",
        actor=manager,
    )
    return rc.record(payment, actor=manager)


def _credits(lines):
    return {(x.account, x.credit) for x in lines if x.credit}


# --- Accounting ------------------------------------------------------------------------------


def test_returned_check_fee_is_income_of_its_own_and_its_reversal_follows(homes):
    from ledger.accounting import journal_lines

    returned = _bounced(homes["lot"], homes["manager"], homes["board"])
    today = timezone.localdate()
    start = today - datetime.timedelta(days=30)
    lines = journal_lines(start, today)
    fee_lines = [x for x in lines if x.account == RETURNED]
    assert [(x.credit, x.debit) for x in fee_lines] == [(3500, 0)]
    # The charge-back stays one of the other owner charges.
    assert (OTHER, 15000) in _credits(lines)
    ledger.reverse_entry(returned.fee, reason="Waived (test)", actor=homes["board"])
    lines = journal_lines(start, today)
    fee_lines = [x for x in lines if x.account == RETURNED]
    assert sorted((x.credit, x.debit) for x in fee_lines) == [(0, 3500), (3500, 0)]
    assert rc.fee_entry_ids() == {returned.fee_id}


def test_closed_months_keep_returned_check_fees_on_the_old_account(w):  # noqa: F811
    """Ledger migration 0080: a returned-check fee in a month closed before
    the new account stays where it was (closed months never change); from
    the first open day the fee is booked to its own account."""
    from ledger.books import closed_figures
    from ledger.books.models import GLMappingChange

    _closed_october(w)
    october_fee = LedgerEntry.objects.unscoped("test").get(description="Gate repair")
    # Make the October charge a returned-check fee, as one recorded then.
    payment = ledger.record_payment(
        lot=w["lot_b"],
        amount_cents=100,
        received_on=datetime.date(2026, 11, 2),
        method="check",
        reference="77",
        actor=w["manager"],
    )
    reversal = ledger.reverse_entry(payment, reason="Check returned", actor=w["board"])
    with system_access("test"):
        ReturnedCheck.objects.create(
            payment=payment, reversal=reversal, fee=october_fee, recorded_by=w["manager"]
        )
    assert closed_figures.drift() != []  # without the migration October would move
    migration = importlib.import_module("ledger.migrations.0080_fees_and_fines")
    migration.keep_closed_months(apps, None)
    change = GLMappingChange.objects.get(key="returned_check_fee")
    assert change.effective_from == datetime.date(2026, 11, 1)
    assert change.new_account == RETURNED
    assert closed_figures.drift() == []
    migration.keep_closed_months(apps, None)  # once only
    assert GLMappingChange.objects.filter(key="returned_check_fee").count() == 1
    october = _accounts_in(datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
    assert RETURNED not in october
    # A November returned-check fee goes to the new account.
    nov_fee = ledger.post_charge(
        lot=w["lot_b"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=2500,
        description="Returned check fee",
        posted_on=datetime.date(2026, 11, 3),
        actor=SYSTEM,
    )
    payment2 = ledger.record_payment(
        lot=w["lot_b"],
        amount_cents=100,
        received_on=datetime.date(2026, 11, 2),
        method="check",
        reference="78",
        actor=w["manager"],
    )
    reversal2 = ledger.reverse_entry(payment2, reason="Check returned", actor=w["board"])
    with system_access("test"):
        ReturnedCheck.objects.create(
            payment=payment2, reversal=reversal2, fee=nov_fee, recorded_by=w["manager"]
        )
    november = _accounts_in(datetime.date(2026, 11, 1), datetime.date(2026, 11, 30))
    assert RETURNED in november
    assert NOV  # the month the new account starts in
    # The tax worksheet counts both as members' income.
    from ledger.models import AccountingSetup

    assert {OTHER, RETURNED} <= closed_figures.accounts_of(
        "returned_check_fee", AccountingSetup.get().accounts()
    )


def test_migration_does_nothing_while_no_month_is_closed(homes):
    from ledger.books.models import GLMappingChange

    migration = importlib.import_module("ledger.migrations.0080_fees_and_fines")
    migration.keep_closed_months(apps, None)
    assert not GLMappingChange.objects.exists()


def test_each_fee_can_have_its_own_budget_line_and_is_otherwise_other_income():
    table = statements.income_accounts()
    assert RETURNED in table[IncomeSource.RETURNED_CHECKS]
    assert RETURNED in table[IncomeSource.OTHER]
    assert "4100 Late fee income" in table[IncomeSource.LATE_FEES]
    assert "4150 Interest on overdue balances" in table[IncomeSource.INTEREST]
    assert "4250 Collection costs recovered" in table[IncomeSource.COLLECTION_COSTS]
    assert "4300 Credit card surcharge income" in table[IncomeSource.CARD_SURCHARGE]


def test_before_the_books_other_income_counts_every_fee_without_its_own_line(homes):
    """Pre-books budget actuals: interest and collection costs were left out
    of Other income before 0.129; a fee with its own line leaves it."""
    lot = homes["lot"]
    for kind, cents in (
        (EntryKind.LATE_FEE, 2500),
        (EntryKind.INTEREST, 300),
        (EntryKind.OTHER_CHARGE, 1000),
    ):
        LedgerEntry.objects.create(
            lot=lot,
            posted_on=timezone.localdate(),
            kind=kind,
            amount_cents=cents,
            description="test",
        )

    def total(source, present):
        with system_access("test"):
            return sum(
                LedgerEntry.objects.filter(ledger.income_entries(source, present)).values_list(
                    "amount_cents", flat=True
                )
            )

    assert total(IncomeSource.OTHER, {IncomeSource.OTHER}) == 3800
    present = {IncomeSource.OTHER, IncomeSource.LATE_FEES}
    assert total(IncomeSource.OTHER, present) == 1300
    assert total(IncomeSource.LATE_FEES, present) == 2500
    assert total(IncomeSource.CARD_SURCHARGE, present) == 0


def test_interest_on_fees_needs_its_citation(homes):
    with pytest.raises(Exception, match="citation"):
        _set("interest.include_fees", "true", homes["board"], citation="")
    _set("interest.include_fees", "true", homes["board"], citation="Declaration § 9.9 (test)")


# --- The schedule ----------------------------------------------------------------------------


def _row(key):
    return next(f for f in fee_schedule.schedule() if f.key == key)


def test_schedule_reads_each_fee_from_its_setting_with_its_citation(homes):
    board = homes["board"]
    _set("late_fee.cents", "2500", board)
    _set("late_fee.grace_days", "15", board)
    _set("resale.fee_cents", "15000", board, citation="Resale fee resolution (test)")
    late = _row("late_fee")
    assert late.charged and late.amount == "$25.00" and late.authority == CITE
    assert "15 days after its due date" in late.applies
    assert late.account == "4100 Late fee income" and late.earns_interest == "No"
    resale_row = _row("resale_fee")
    assert resale_row.who_pays == "The seller"
    assert resale_row.authority == "Resale fee resolution (test)"
    returned = _row("returned_check_fee")
    assert not returned.charged and returned.why_not
    assert returned.account == RETURNED
    fines = _row("fines")
    assert not fines.charged and "5302(a)(11)" in fines.why_not
    capital = _row("capital_contribution")
    assert capital.fund == "reserve" and not capital.on_certificate
    surcharge = _row("card_surcharge")
    assert surcharge.lien.startswith("Never owed")
    # Charged fees first.
    rows = fee_schedule.schedule()
    assert [r.charged for r in rows] == sorted((r.charged for r in rows), reverse=True)


def test_certificate_item_3_lists_the_fees_charged_today(homes):
    text = fee_schedule.certificate_text()
    assert "Late fee" not in text
    _set("late_fee.cents", "2500", homes["board"])
    _set("collections.returned_check_fee_cents", "3500", homes["board"])
    text = fee_schedule.certificate_text()
    assert "Late fee: $25.00." in text and CITE in text
    assert "Returned check fee: $35.00." in text
    assert "Fines" not in text and "Capital contribution" not in text


def test_resale_prefill_takes_item_3_from_the_schedule(homes):
    _set("late_fee.cents", "2500", homes["board"])
    with system_access("test"):
        req = ledger.request_resale(lot=homes["lot"], requester_name="Seller", actor=homes["owner"])
    values, source = resale.prefill(req)
    assert values["other_fees"] == fee_schedule.certificate_text()
    assert "Late fee: $25.00." in values["other_fees"]
    assert resale.FEES_SOURCE in source


# --- The page --------------------------------------------------------------------------------


def test_owners_read_the_schedule_without_the_books(client, homes):
    _set("late_fee.cents", "2500", homes["board"])
    client.force_login(homes["owner"])
    page = client.get(reverse("fees_and_fines"))
    assert page.status_code == 200
    body = page.content.decode()
    assert "Fees and fines" in body and "$25.00" in body and CITE in body
    assert 'data-testid="fee-account"' not in body
    assert "Booked to" not in body
    # Payment screens never name the payment supplier.
    assert "Stripe" not in body


def test_board_sees_accounts_budget_lines_and_settings(client, homes):
    _set("late_fee.cents", "2500", homes["board"])
    client.force_login(homes["board"])
    body = client.get(reverse("fees_and_fines")).content.decode()
    assert "4100 Late fee income" in body and RETURNED in body
    assert 'data-testid="fee-budget"' in body
    assert f"{reverse('community_settings')}#rule-late_fee.cents" in body
    assert "Stripe" not in body


def test_manager_sees_the_books_but_no_setting_links(client, homes):
    client.force_login(homes["manager"])
    body = client.get(reverse("fees_and_fines")).content.decode()
    assert 'data-testid="fee-account"' in body
    assert "#rule-late_fee.cents" not in body


def test_budget_and_money_and_finance_overview_link_the_schedule(client, homes):
    client.force_login(homes["owner"])
    body = client.get(reverse("owner_budget"), follow=True).content.decode()
    assert reverse("fees_and_fines") in body
    client.force_login(homes["board"])
    body = client.get(reverse("finance_overview")).content.decode()
    assert reverse("fees_and_fines") in body


# --- Check convenience fee (owner 2026-12-17) ------------------------------------------------


def _checks_on(board, fee="200", citation=CITE):
    _set("payments.accept_checks", "yes", board)
    if fee is not None:
        _set("payments.check_fee_cents", fee, board, citation=citation)


def _check(lot, manager, ref="2001", method="check"):
    return ledger.record_payment(
        lot=lot,
        amount_cents=10000,
        received_on=timezone.localdate(),
        method=method,
        reference=ref,
        actor=manager,
    )


def test_check_fee_is_charged_once_per_check_and_booked_to_its_own_account(homes):
    from ledger.accounting import journal_lines
    from ledger.models_collect import CheckFee

    _checks_on(homes["board"])
    payment = _check(homes["lot"], homes["manager"])
    with system_access("test"):
        row = CheckFee.objects.get(payment=payment)
    assert row.fee.amount_cents == 200 and row.fee.kind == EntryKind.OTHER_CHARGE
    assert CITE in row.fee.description
    assert row.fee.account_id == payment.account_id
    _check(homes["lot"], homes["manager"], ref="cash-1", method="cash")
    with system_access("test"):
        assert CheckFee.objects.count() == 1  # cash carries no check fee
    today = timezone.localdate()
    lines = journal_lines(today - datetime.timedelta(days=1), today)
    assert ("4130 Check payment fees", 200) in _credits(lines)
    assert statements.income_accounts()[IncomeSource.CHECK_FEES] == ["4130 Check payment fees"]


def test_no_check_fee_without_a_resolution_or_while_checks_are_not_accepted(homes):
    from ledger.models_collect import CheckFee

    with pytest.raises(Exception, match="citation"):
        _set("payments.check_fee_cents", "200", homes["board"], citation="")
    _set("payments.check_fee_cents", "200", homes["board"])
    _set("payments.accept_checks", "no", homes["board"])
    _check(homes["lot"], homes["manager"])
    with system_access("test"):
        assert not CheckFee.objects.exists()
    assert not _row("check_fee").charged
    # The system's own payments (imports) never carry it.
    _set("payments.accept_checks", "yes", homes["board"])
    ledger.record_payment(
        lot=homes["lot"],
        amount_cents=500,
        received_on=timezone.localdate(),
        method="check",
        reference="imp-1",
        actor=SYSTEM,
    )
    with system_access("test"):
        assert not CheckFee.objects.exists()


def test_a_returned_check_takes_its_check_fee_back(homes):
    from ledger.models_collect import CheckFee

    _checks_on(homes["board"])
    payment = _check(homes["lot"], homes["manager"])
    rc.record(payment, actor=homes["manager"])
    with system_access("test"):
        fee = CheckFee.objects.get(payment=payment).fee
        assert LedgerEntry.objects.filter(reverses=fee).exists()


def test_owners_are_told_the_check_fee_before_paying_by_check(client, homes):
    from payments import services as payment_services

    _checks_on(homes["board"])
    assert "$2.00 convenience fee" in payment_services.check_lead(online=False)
    client.force_login(homes["owner"])
    body = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="check-fee"' in body and "$2.00 convenience fee" in body
    row = _row("check_fee")
    assert row.charged and row.amount == "$2.00" and row.account == "4130 Check payment fees"
    assert "Check payment fee: $2.00." in fee_schedule.certificate_text()


def test_closed_months_keep_paper_fees_on_the_old_account(w):  # noqa: F811
    """Ledger migration 0082 (0.129.0): paper statement fees posted in a
    month closed before the move stay on the other owner charges account;
    from the first open day they go to 4920."""
    from ledger.books.models import GLMappingChange

    _closed_october(w)
    migration = importlib.import_module("ledger.migrations.0082_paper_fee_account")
    migration.keep_closed_months(apps, None)
    change = GLMappingChange.objects.get(key="paper_fee")
    assert change.effective_from == datetime.date(2026, 11, 1)
    assert change.new_account == "4920 Paper statement fees"
    assert change.old_account == OTHER
    migration.keep_closed_months(apps, None)  # once only
    assert GLMappingChange.objects.filter(key="paper_fee").count() == 1


# --- 0.129.0 review fixes ----------------------------------------------------------------------


def _moved(entry):
    """What a move to another account leaves (ledger.services.move_entries):
    a reversal of the entry and a copy of it (``moved_from``)."""
    with system_access("test"):
        LedgerEntry.objects.create(
            lot_id=entry.lot_id,
            posted_on=entry.posted_on,
            kind=EntryKind.REVERSAL,
            amount_cents=-entry.amount_cents,
            reverses=entry,
            description=f"Moved: #{entry.pk}",
        )
        return LedgerEntry.objects.create(
            lot_id=entry.lot_id,
            account_id=entry.account_id,
            posted_on=entry.posted_on,
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            moved_from=entry,
        )


def test_a_moved_check_fee_stays_on_its_own_account_and_goes_back_with_its_check(homes):
    """BUG-002: a fee copied to another account by a move is still the fee."""
    from ledger.accounting import journal_lines
    from ledger.models_collect import CheckFee

    _checks_on(homes["board"])
    payment = _check(homes["lot"], homes["manager"])
    with system_access("test"):
        fee = CheckFee.objects.get(payment=payment).fee
    fee_copy = _moved(fee)
    payment_copy = _moved(payment)
    assert fee_copy.pk in rc.check_fee_entry_ids()
    today = timezone.localdate()
    lines = journal_lines(today - datetime.timedelta(days=1), today)
    own = [(x.credit, x.debit) for x in lines if x.account == "4130 Check payment fees"]
    assert sorted(own) == [(0, 200), (200, 0), (200, 0)]  # fee, its move out, its copy
    rc.record(payment_copy, actor=homes["manager"])
    with system_access("test"):
        assert LedgerEntry.objects.filter(reverses=fee_copy).exists()


def test_reversing_a_check_payment_takes_its_fee_back(homes):
    """BUG-003: a check payment reversed as entered in error leaves no fee."""
    from ledger.models_collect import CheckFee

    _checks_on(homes["board"])
    payment = _check(homes["lot"], homes["manager"])
    ledger.reverse_entry(payment, reason="Wrong home (test)", actor=homes["board"])
    with system_access("test"):
        fee = CheckFee.objects.get(payment=payment).fee
        assert LedgerEntry.objects.filter(reverses=fee).count() == 1


def test_a_check_fee_that_cannot_post_leaves_no_payment(homes, monkeypatch):
    """BUG-004: the payment and its fee are saved together or not at all."""
    _checks_on(homes["board"])

    def refuse(*_a, **_kw):
        raise ledger.LedgerError("refused (test)")

    monkeypatch.setattr(ledger, "_charge_check_fee", refuse)
    with pytest.raises(ledger.LedgerError):
        _check(homes["lot"], homes["manager"])
    with system_access("test"):
        assert not LedgerEntry.objects.filter(kind=EntryKind.PAYMENT).exists()


def test_a_fee_line_never_reads_the_charge_backs_of_closed_months(w):  # noqa: F811
    """BUG-001: after the move off 4910 with closed months, the returned
    check budget source reads its own account only; 4910 stays Other
    income's (charge-backs still post there)."""
    _closed_october(w)
    for name in ("0080_fees_and_fines", "0082_paper_fee_account"):
        importlib.import_module(f"ledger.migrations.{name}").keep_closed_months(apps, None)
    table = statements.income_accounts()
    assert OTHER not in table[IncomeSource.RETURNED_CHECKS]
    assert OTHER not in table[IncomeSource.PAPER_FEES]
    assert OTHER in table[IncomeSource.OTHER]


def test_reversing_a_fee_from_a_closed_month_books_to_its_old_account(w):  # noqa: F811
    """SEC-001: a reversal follows the account its fee was booked to."""
    from ledger.accounting import journal_lines

    _closed_october(w)
    october_fee = LedgerEntry.objects.unscoped("test").get(description="Gate repair")
    payment = ledger.record_payment(
        lot=w["lot_b"],
        amount_cents=100,
        received_on=datetime.date(2026, 11, 2),
        method="check",
        reference="79",
        actor=w["manager"],
    )
    reversal = ledger.reverse_entry(payment, reason="Check returned", actor=w["board"])
    with system_access("test"):
        ReturnedCheck.objects.create(
            payment=payment, reversal=reversal, fee=october_fee, recorded_by=w["manager"]
        )
    importlib.import_module("ledger.migrations.0080_fees_and_fines").keep_closed_months(apps, None)
    waived = ledger.reverse_entry(october_fee, reason="Waived (test)", actor=w["board"])
    lines = journal_lines(waived.posted_on, waived.posted_on)
    debits = [x.account for x in lines if x.ref == f"L{waived.pk}" and x.debit]
    assert debits == [OTHER]


# --- Aikido PR 210 ---------------------------------------------------------------------------


def _sold(homes):
    """The home sold 20 days ago: (seller's closed account, buyer's account)."""
    from community.models import Account, Person

    buyer = make_member()
    with system_access("test"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(
        homes["lot"],
        new_owners=[person],
        transfer_date=timezone.localdate() - datetime.timedelta(days=20),
        actor=homes["board"],
    )
    with system_access("test"):
        return list(Account.objects.filter(lot=homes["lot"]).order_by("opened_on", "id"))


def test_moving_a_check_payment_to_a_former_owners_account_takes_its_fee_back(homes):
    """A check the board moves onto the seller's closed account is a closing
    check (owner 2026-12-18): its fee is taken back, not moved."""
    from ledger.models_collect import CheckFee

    board, lot = homes["board"], homes["lot"]
    _checks_on(board)
    seller_account, buyer_account = _sold(homes)
    payment = _check(lot, homes["manager"])
    assert payment.account_id == buyer_account.pk
    moved = ledger.reassign_entry(
        payment, account_id=seller_account.pk, reason="Seller's check (test)", actor=board
    )
    with system_access("test"):
        fee = CheckFee.objects.get(payment=payment).fee
        waived = LedgerEntry.objects.get(reverses=fee)
        assert not LedgerEntry.objects.filter(moved_from=fee).exists()
    assert "Closing check" in waived.description
    assert ledger.live_copy(fee) is None
    rc.record(moved, actor=homes["manager"])  # nothing left to take back
    with system_access("test"):
        assert LedgerEntry.objects.filter(reverses=fee).count() == 1


def test_a_check_moved_back_from_a_former_owners_account_carries_its_fee_again(homes):
    """Release review BUG-004: a check moved onto the seller's account by
    mistake and back to the current account gets its fee back."""
    from ledger.models_collect import CheckFee

    board, lot = homes["board"], homes["lot"]
    _checks_on(board)
    seller_account, buyer_account = _sold(homes)
    payment = _check(lot, homes["manager"])
    there = ledger.reassign_entry(
        payment, account_id=seller_account.pk, reason="Seller's check (test)", actor=board
    )
    back = ledger.reassign_entry(
        there, account_id=buyer_account.pk, reason="Moved by mistake (test)", actor=board
    )
    assert back.account_id == buyer_account.pk
    with system_access("test"):
        fee = CheckFee.objects.get(payment=payment).fee
        live = ledger.live_copy(fee)
    assert live is not None and live.account_id == buyer_account.pk
    assert live.amount_cents == fee.amount_cents


def test_a_closing_check_on_a_former_owners_account_carries_no_fee(homes):
    """Owner 2026-12-18: closing checks are exempt from the check fee."""
    from ledger.models_collect import CheckFee

    _checks_on(homes["board"])
    seller_account, _buyer_account = _sold(homes)
    payment = ledger.record_payment(
        lot=homes["lot"],
        amount_cents=10000,
        received_on=timezone.localdate(),
        method="check",
        reference="SETTLE-1",
        account_id=seller_account.pk,
        actor=homes["manager"],
    )
    assert payment.account_id == seller_account.pk
    with system_access("test"):
        assert not CheckFee.objects.filter(payment=payment).exists()
    # Recorded, so a check put on a closed account to skip the fee shows
    # (release review EXP-004).
    from audit.models import AuditEvent

    skipped = AuditEvent.objects.get(action="ledger.check_fee_not_charged")
    assert skipped.metadata["reason"] == "closing_check"
    # A check on the current owners' account still carries it.
    current = _check(homes["lot"], homes["manager"], ref="2002")
    with system_access("test"):
        assert CheckFee.objects.filter(payment=current).exists()


def test_a_check_on_a_future_buyers_account_still_carries_the_fee(homes):
    """Aikido PR 213: only a former owner's closed account makes a closing
    check; a sale recorded ahead of its date leaves the buyer's account open
    later, and a check put there still carries the fee."""
    from community.models import Account, Person
    from ledger.models_collect import CheckFee

    _checks_on(homes["board"])
    buyer = make_member()
    with system_access("test"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(
        homes["lot"],
        new_owners=[person],
        transfer_date=timezone.localdate() + datetime.timedelta(days=10),
        actor=homes["board"],
    )
    with system_access("test"):
        future = Account.objects.filter(lot=homes["lot"]).order_by("opened_on", "id").last()
    assert future.opened_on > timezone.localdate()
    payment = ledger.record_payment(
        lot=homes["lot"],
        amount_cents=10000,
        received_on=timezone.localdate(),
        method="check",
        reference="EARLY-1",
        account_id=future.pk,
        actor=homes["manager"],
    )
    with system_access("test"):
        assert CheckFee.objects.filter(payment=payment).exists()


def test_the_schedule_charges_only_what_the_posting_paths_charge(homes):
    """Uncited fees and a zero card cost charge nothing, and the schedule
    and certificate item 3 say so."""
    board = homes["board"]
    _set("collections.returned_check_fee_cents", "3500", board, citation="")
    returned = _row("returned_check_fee")
    assert not returned.charged and "no citation" in returned.why_not
    assert "Returned check fee" not in fee_schedule.certificate_text()
    _set("collections.mailing_costs_chargeable", "true", board, citation="")
    assert not _row("mailing_costs").charged
    _set("payments.credit_card_surcharge_bp", "300", board)
    _set("payments.cost_credit_bp", "0", board)
    _set("payments.cost_credit_fixed_cents", "0", board)
    surcharge = _row("card_surcharge")
    assert not surcharge.charged


def test_check_instructions_in_help_and_my_items_name_the_check_fee(homes):
    from community import help as owner_help
    from core.my_items import offline_payment

    _checks_on(homes["board"])
    assert "$2.00 convenience fee" in offline_payment(homes["lot"])["note"]
    texts = [p for s in owner_help._paying() + owner_help._switching() for p in s.paras]
    assert sum("$2.00 convenience fee" in p for p in texts) == 2


def test_a_historic_budget_keeps_each_fee_its_own_source():
    from ledger.budget_prep import _income_source
    from ledger.models import AccountingSetup

    gl = AccountingSetup.get().accounts()
    assert _income_source(gl["late_fee"], gl) == IncomeSource.LATE_FEES
    assert _income_source(gl["check_fee"], gl) == IncomeSource.CHECK_FEES
    assert _income_source(gl["paper_fee"], gl) == IncomeSource.PAPER_FEES
    assert _income_source(gl["assessment"], gl) == IncomeSource.ASSESSMENTS
    assert _income_source("4990 Something else", gl) == IncomeSource.OTHER
