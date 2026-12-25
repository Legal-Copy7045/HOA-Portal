"""Owner suggestions for deposits without a reference (0.48.0, D123), on the
44 x $40 fixture: a bank line that names an owner's last name or the home's
street number and name suggests that owner's account; nothing is matched on
the amount alone or automatically; a board member confirms with one click,
audited; the manager, the auditor and owners cannot."""

from __future__ import annotations

import datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Account, Person, Role
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting as acc
from ledger import services as ledger_services
from ledger.bankfeeds import imports, owner_hints, services
from ledger.bankfeeds.base import BankFeedError
from ledger.bankfeeds.matching import active_matches
from ledger.books import coding, funds, workbench
from ledger.books.models import Fund
from ledger.models import AccountingSetup, BankTransaction, LedgerEntry

pytestmark = pytest.mark.django_db

HOMES = 44
TEXT = "MOBILE DEPOSIT HOA ASSESSMENT"
OCT = "2026-10"
START = datetime.date(2026, 9, 30)
SURNAMES = ["Quillfeather", "Brambleton", "O'Hartigan", "Vexley Jr."]


@pytest.fixture
def w():
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    owners = []
    for h in range(HOMES):
        lot = LotFactory(street_address=f"{h + 1} Fictional Lane")
        user = make_member(lots=[lot])
        name = f"Test {SURNAMES[h]}" if h < len(SURNAMES) else f"Test Person{h}"
        with system_access("test"):
            Person.objects.filter(user=user).update(display_name=name)
            account = Account.objects.get(lot=lot)
        owners.append({"lot": lot, "user": user, "account": account})
    rows = ["Date,Description,Amount"] + [
        f"2026-10-{1 + h % 9:02d},{TEXT},40.00" for h in range(HOMES - 3)
    ]
    rows += [
        "2026-10-05,ZELLE FROM T QUILLFEATHER,40.00",
        "2026-10-06,MOBILE DEPOSIT 7 FICTIONAL LN,40.00",
        "2026-10-07,ACH CREDIT OHARTIGAN T,40.00",
    ]
    imp = imports.start(
        conn, SimpleUploadedFile("oct.csv", ("\n".join(rows) + "\n").encode()), actor=board
    )
    imp = imports.set_mapping(imp, {"date": 0, "description": 1, "amount": 2}, actor=board)
    imports.commit(imp, actor=board)
    return {
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "conn": conn,
        "setup": funds.setup_for(conn.pk),
        "owners": owners,
    }


def _owner_suggestions(w):
    return [s for s in workbench.build(w["setup"], OCT).suggestions if s["kind"] == "owner"]


def test_normalising():
    assert owner_hints.last_name("Test O'Hartigan") == "OHARTIGAN"
    assert owner_hints.last_name("Test Vexley Jr.") == "VEXLEY"
    assert owner_hints.last_name("Test Person 12") == ""  # a number is not a name
    assert owner_hints.last_name("A Li") == ""  # too short to tell
    assert owner_hints.street_words("12 Oak Creek Lane\nTownship") == ["12", "OAK", "CREEK"]
    assert owner_hints.street_words("07 Fictional Ln.") == ["7", "FICTIONAL"]
    assert owner_hints.street_words("Lot without number") == []


def test_only_the_lines_naming_an_owner_get_a_suggestion(w):
    found = _owner_suggestions(w)
    by_text = {s["line"].description: s["hint"] for s in found}
    assert set(by_text) == {
        "ZELLE FROM T QUILLFEATHER",
        "MOBILE DEPOSIT 7 FICTIONAL LN",
        "ACH CREDIT OHARTIGAN T",
    }
    assert by_text["ZELLE FROM T QUILLFEATHER"].account_id == w["owners"][0]["account"].pk
    assert by_text["ZELLE FROM T QUILLFEATHER"].why == "name"
    assert by_text["MOBILE DEPOSIT 7 FICTIONAL LN"].account_id == w["owners"][6]["account"].pk
    assert by_text["MOBILE DEPOSIT 7 FICTIONAL LN"].why == "address"
    assert by_text["ACH CREDIT OHARTIGAN T"].account_id == w["owners"][2]["account"].pk
    # The 41 lines of $40 that name nobody stay for a person to assign.
    assert len(found) == 3


def test_never_matched_automatically(w, settings):
    from community import services as community

    community.set_rule(key="books.auto_match", value="true", citation="t", actor=w["board"])
    coding.auto_match()
    assert not active_matches().exists()
    with system_access("test"):
        assert not LedgerEntry.objects.filter(kind="payment").exists()


def test_confirm_records_deposits_and_matches_and_is_audited(w):
    s = next(x for x in _owner_suggestions(w) if x["hint"].why == "address")
    owner = w["owners"][6]
    match = owner_hints.confirm(
        s["line"], lot_id=owner["lot"].pk, account_id=owner["account"].pk, actor=w["board"]
    )
    with system_access("test"):
        payment = LedgerEntry.objects.get(kind="payment", lot=owner["lot"])
    assert payment.amount_cents == -4000 and payment.account_id == owner["account"].pk
    assert payment.posted_on == datetime.date(2026, 10, 6)
    assert match.kind == "deposit" and active_matches().count() == 1
    event = AuditEvent.objects.get(action="bank_feed.owner_match_confirmed")
    assert event.metadata["why"] == "address" and event.metadata["payment_recorded"] is True
    assert "Fictional" not in str(event.metadata)
    assert len(_owner_suggestions(w)) == 2  # this line is matched now
    with pytest.raises(BankFeedError):
        owner_hints.confirm(
            s["line"], lot_id=owner["lot"].pk, account_id=owner["account"].pk, actor=w["board"]
        )


def test_confirm_uses_an_existing_deposit_of_that_account(w):
    owner = w["owners"][0]
    payment = ledger_services.record_payment(
        lot=owner["lot"],
        amount_cents=4000,
        received_on=datetime.date(2026, 10, 4),
        actor=w["manager"],
    )
    deposit = acc.create_deposit(
        entry_ids=[payment.pk], deposited_on=datetime.date(2026, 10, 4), actor=w["board"]
    )
    s = next(x for x in _owner_suggestions(w) if x["hint"].why == "name")
    match = owner_hints.confirm(
        s["line"], lot_id=owner["lot"].pk, account_id=owner["account"].pk, actor=w["board"]
    )
    assert match.object_id == deposit.pk
    with system_access("test"):
        assert LedgerEntry.objects.filter(kind="payment").count() == 1  # nothing added
    assert (
        AuditEvent.objects.get(action="bank_feed.owner_match_confirmed").metadata[
            "payment_recorded"
        ]
        is False
    )


def test_an_account_the_line_does_not_name_is_refused(w):
    line = BankTransaction.objects.get(description="ZELLE FROM T QUILLFEATHER")
    other = w["owners"][5]
    with pytest.raises(BankFeedError):
        owner_hints.confirm(
            line, lot_id=other["lot"].pk, account_id=other["account"].pk, actor=w["board"]
        )


def test_a_board_member_confirms_on_the_page_others_cannot(client, w):
    line = BankTransaction.objects.get(description="ACH CREDIT OHARTIGAN T")
    owner = w["owners"][2]
    url = reverse("books_workbench", args=[w["conn"].pk]) + f"?period={OCT}"
    form = {
        "period": OCT,
        "action": "owner",
        "line": line.pk,
        "lot": owner["lot"].pk,
        "account": owner["account"].pk,
    }
    for who in ("manager", "auditor"):
        client.force_login(w[who])
        assert client.post(url, form).status_code == 403
    client.force_login(owner["user"])
    assert client.post(url, form).status_code in (403, 404)
    assert not active_matches().exists()
    client.force_login(w["board"])
    page = client.get(url).content.decode()
    assert 'data-testid="owner-suggestion"' in page
    client.post(url, form)
    assert active_matches().count() == 1


def test_a_board_member_on_that_account_cannot_confirm_their_own_payment(w):
    owner = w["owners"][0]
    from community import services as community

    with system_access("test"):
        person = Person.objects.get(user=owner["user"])
    community.record_board_seat(
        person=person,
        seat_type="owner_elected",
        term_start=datetime.date(2026, 1, 1),
        actor=SYSTEM,
    )
    line = BankTransaction.objects.get(description="ZELLE FROM T QUILLFEATHER")
    from django.core.exceptions import PermissionDenied

    with pytest.raises((PermissionDenied, ValueError)):
        owner_hints.confirm(
            line, lot_id=owner["lot"].pk, account_id=owner["account"].pk, actor=owner["user"]
        )
    assert not active_matches().exists()


def test_a_board_member_never_confirms_a_match_on_their_own_account(w):
    """CodeRabbit sweep (payments): own matters on the existing-deposit
    branch too, where no payment is recorded."""
    owner = w["owners"][0]
    payment = ledger_services.record_payment(
        lot=owner["lot"],
        amount_cents=4000,
        received_on=datetime.date(2026, 10, 4),
        actor=w["manager"],
    )
    acc.create_deposit(
        entry_ids=[payment.pk], deposited_on=datetime.date(2026, 10, 4), actor=w["board"]
    )
    co_owner_on_board = make_member(board=True, lots=[owner["lot"]])
    s = next(x for x in _owner_suggestions(w) if x["hint"].why == "name")
    with pytest.raises(BankFeedError):
        owner_hints.confirm(
            s["line"],
            lot_id=owner["lot"].pk,
            account_id=owner["account"].pk,
            actor=co_owner_on_board,
        )
    assert not AuditEvent.objects.filter(action="bank_feed.owner_match_confirmed").exists()


def test_a_line_matched_meanwhile_is_refused_before_the_own_matter_step(w, monkeypatch):
    """#456: a sole board member's solo approval is recorded by that step."""
    from ledger.bankfeeds import matching

    s = next(x for x in _owner_suggestions(w) if x["hint"].why == "address")
    owner = w["owners"][6]
    asked = []
    monkeypatch.setattr(ledger_services, "_refuse_own", lambda *args, **kwargs: asked.append(1))
    monkeypatch.setattr(matching, "_taken", lambda: ({s["line"].pk}, set()))
    with pytest.raises(BankFeedError, match="already matched"):
        owner_hints.confirm(
            s["line"], lot_id=owner["lot"].pk, account_id=owner["account"].pk, actor=w["board"]
        )
    assert asked == []


def test_a_payment_already_recorded_is_deposited_never_credited_twice(w):
    """CodeRabbit sweep, payments F008: the manager had recorded the payment but made no
    deposit yet; confirming the bank line credited the owner a second time."""
    owner = w["owners"][0]

    def record(day):
        return ledger_services.record_payment(
            lot=owner["lot"],
            amount_cents=4000,
            received_on=datetime.date(2026, 10, day),
            actor=w["manager"],
        )

    first = record(4)
    s = next(x for x in _owner_suggestions(w) if x["hint"].why == "name")

    def confirm():
        return owner_hints.confirm(
            s["line"], lot_id=owner["lot"].pk, account_id=owner["account"].pk, actor=w["board"]
        )

    second = record(5)
    with pytest.raises(owner_hints.BankFeedError, match="2 payments of this amount"):
        confirm()
    ledger_services.reverse_entry(second, reason="Entered twice", actor=w["board"])
    match = confirm()
    with system_access("test"):
        assert LedgerEntry.objects.filter(kind="payment", reversed_by=None).get() == first
        from ledger.models import DepositItem

        assert DepositItem.objects.get(batch_id=match.object_id).entry_id == first.pk
