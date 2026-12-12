"""Bad-debt write-offs (owner-approved, 0.55.0): ledger/writeoffs.py."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.db_roles import append_only_tables
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting, allocation, services, writeoffs
from ledger.books import periods
from ledger.models import (
    AccountingSetup,
    CollectionCase,
    EntryKind,
    LedgerEntry,
    RecoveryMethod,
    WriteOff,
    WriteOffPosting,
)

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


@pytest.fixture
def w():
    lot = LotFactory(street_address="1 Alpha Way")
    other = LotFactory(street_address="2 Bravo Way")
    owner = make_member(lots=[lot])
    other_owner = make_member(lots=[other])
    board = make_member(board=True)
    board2 = make_member(board=True)
    own_lot = LotFactory(street_address="4 Bravo Way")
    board_owner = make_member(board=True, lots=[own_lot])
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    fee = services.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=12000,
        description="Pond fine",
        posted_on=TODAY - datetime.timedelta(days=200),
        actor=SYSTEM,
    )
    fee2 = services.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=3000,
        description="Gate fee",
        posted_on=TODAY - datetime.timedelta(days=150),
        actor=SYSTEM,
    )
    return {
        "lot": lot,
        "other": other,
        "owner": owner,
        "other_owner": other_owner,
        "board": board,
        "board2": board2,
        "board_owner": board_owner,
        "own_lot": own_lot,
        "manager": manager,
        "auditor": auditor,
        "fee": fee,
        "fee2": fee2,
    }


def _propose(w, actor=None, charges=None, lot=None, **kw):
    kw.setdefault("reason", "bankruptcy")
    kw.setdefault("citation", "Collection policy §6")
    kw.setdefault("lien", "none")
    return writeoffs.propose(
        lot=lot or w["lot"],
        charge_ids=charges or [w["fee"].pk, w["fee2"].pk],
        actor=actor or w["board"],
        **kw,
    )


def _entries(**kw):
    with system_access("t"):
        return list(LedgerEntry.objects.filter(**kw).order_by("id"))


# --- Propose and approve --------------------------------------------------------------------


def test_approval_closes_the_charges_without_reversing_them(w):
    wo = _propose(w)
    assert wo.total_cents == 15000 and writeoffs.status(wo) == "proposed"
    # A partial payment arrives before approval: only what is open is written off.
    services.record_payment(
        lot=w["lot"], amount_cents=2000, received_on=TODAY, reference="101", actor=w["board"]
    )
    postings = writeoffs.approve(wo, actor=w["board2"])
    assert writeoffs.status(wo) == "approved"
    assert sum(p.amount_cents for p in postings) == 13000
    assert services.balance(w["lot"].pk) == 0
    assert allocation.open_charges(w["lot"].pk) == []
    offs = _entries(kind=EntryKind.WRITE_OFF)
    assert [e.amount_cents for e in offs] == [-10000, -3000]
    assert offs[0].description == "Written off: Pond fine"
    # The original charges stay, unreversed, and read "Written off".
    assert not _entries(kind=EntryKind.REVERSAL)
    views = {c.entry.pk: c for c in allocation.charges(w["lot"].pk, open_only=False)}
    assert views[w["fee"].pk].status == "written_off"
    assert views[w["fee"].pk].status_label == "Written off"
    assert [p.amount_cents for p in views[w["fee"].pk].payments] == [2000]
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"writeoff.proposed", "writeoff.approved"} <= actions
    with pytest.raises(writeoffs.WriteOffError, match="waiting for approval"):
        writeoffs.approve(wo, actor=w["board2"])


def test_two_people_and_the_manager_never_approves(w):
    wo = _propose(w, actor=w["manager"])  # the manager may propose
    with pytest.raises(PermissionDenied):
        writeoffs.approve(wo, actor=w["manager"])
    wo2 = _propose(
        w,
        lot=w["other"],
        charges=[
            services.post_charge(
                lot=w["other"],
                kind="other_charge",
                amount_cents=500,
                description="Small fee",
                actor=SYSTEM,
            ).pk
        ],
        reason="small",
    )
    with pytest.raises(writeoffs.WriteOffError, match="another board member"):
        writeoffs.approve(wo2, actor=w["board"])
    writeoffs.approve(wo2, actor=w["board2"])
    writeoffs.approve(wo, actor=w["board"])  # proposed by the manager: one board member
    with pytest.raises(PermissionDenied):
        _propose(w, actor=w["owner"])
    with pytest.raises(PermissionDenied):
        _propose(w, actor=w["auditor"])


def test_a_charge_sits_in_one_pending_proposal_and_needs_reason_and_citation(w):
    _propose(w, charges=[w["fee"].pk])
    with pytest.raises(writeoffs.WriteOffError, match="open charges"):
        _propose(w, charges=[w["fee"].pk])
    with pytest.raises(writeoffs.WriteOffError, match="Cite"):
        _propose(w, charges=[w["fee2"].pk], citation=" ")
    with pytest.raises(writeoffs.WriteOffError, match="Say why"):
        _propose(w, charges=[w["fee2"].pk], reason="other")
    with pytest.raises(writeoffs.WriteOffError, match="lien"):
        _propose(w, charges=[w["fee2"].pk], lien="maybe")
    with pytest.raises(writeoffs.WriteOffError, match="open charges"):
        # Another home's charge.
        other = services.post_charge(
            lot=w["other"], kind="other_charge", amount_cents=500, description="x", actor=SYSTEM
        )
        _propose(w, charges=[other.pk])


def test_declined_write_off_leaves_the_charges_open(w):
    wo = _propose(w)
    with pytest.raises(writeoffs.WriteOffError, match="Say why"):
        writeoffs.decline(wo, note="", actor=w["board2"])
    writeoffs.decline(wo, note="Still collectible", actor=w["board2"])
    assert writeoffs.status(wo) == "declined"
    assert services.balance(w["lot"].pk) == 15000
    with pytest.raises(writeoffs.WriteOffError):
        writeoffs.approve(wo, actor=w["board2"])
    _propose(w)  # free to propose again


def test_recusal_never_on_ones_own_home(w):
    own_lot = w["own_lot"]
    charge = services.post_charge(
        lot=own_lot, kind="other_charge", amount_cents=900, description="Own fee", actor=SYSTEM
    )
    with pytest.raises(writeoffs.WriteOffError, match="own home"):
        writeoffs.propose(
            lot=own_lot,
            charge_ids=[charge.pk],
            reason="small",
            citation="c",
            lien="none",
            actor=w["board_owner"],
        )
    wo = writeoffs.propose(
        lot=own_lot,
        charge_ids=[charge.pk],
        reason="small",
        citation="c",
        lien="none",
        actor=w["board"],
    )
    with pytest.raises(writeoffs.WriteOffError, match="own home"):
        writeoffs.approve(wo, actor=w["board_owner"])
    with pytest.raises(writeoffs.WriteOffError, match="own home"):
        writeoffs.decline(wo, note="no", actor=w["board_owner"])
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    writeoffs.approve(wo, actor=w["board2"])


def test_a_sellers_account_is_still_their_own_after_the_sale(w):
    """D87: a former owner on the board cannot write off their old account."""
    from community import services as community

    seller = make_member(board=True, lots=[w["other"]])
    charge = services.post_charge(
        lot=w["other"], kind="other_charge", amount_cents=700, description="Old", actor=SYSTEM
    )
    account_id = charge.account_id
    buyer = make_member()
    community.transfer_lot(
        w["other"],
        new_owners=[buyer.person],
        transfer_date=TODAY,
        actor=SYSTEM,
    )
    with pytest.raises(writeoffs.WriteOffError):
        writeoffs.propose(
            lot=w["other"],
            account_id=account_id,
            charge_ids=[charge.pk],
            reason="foreclosure",
            citation="c",
            lien="none",
            actor=seller,
        )


# --- Books, collections, statement --------------------------------------------------------


def test_the_journal_books_bad_debt_in_the_charges_fund(w):
    from ledger import special_assessments as sa

    special = sa.levy(
        title="Pond levy",
        purpose="Pond",
        total_cents=4000,
        due_dates=[TODAY],
        resolution_ref="Resolution 2026-20",
        fund="reserve",
        actor=w["board"],
    )
    sa.post_due(actor=SYSTEM)
    installment = _entries(lot=w["lot"], kind=EntryKind.SPECIAL_ASSESSMENT)[0]
    assert special.pk and writeoffs.charge_fund(installment) == "reserve"
    wo = _propose(w, charges=[w["fee"].pk, installment.pk], reason="foreclosure")
    writeoffs.approve(wo, actor=w["board2"])
    lines = [x for x in accounting.journal_lines(TODAY, TODAY) if x.journal == "Owner write-offs"]
    debit = {(x.account, x.fund): x.debit for x in lines if x.debit}
    assert debit[("6800 Bad debt", "operating")] == 12000
    assert debit[("6800 Bad debt", "reserve")] == installment.amount_cents
    credit = sum(x.credit for x in lines if x.account == "1200 Owner receivables")
    assert credit == 12000 + installment.amount_cents
    assert AccountingSetup.get().accounts()["bad_debt"] == "6800 Bad debt"


def test_collections_stop_and_the_open_case_closes(w, settings):
    settings.LEDGER_LATE_FEES_ENABLED = True
    case = services.open_case(lot=w["lot"], actor=w["board"])
    assert services.past_due(w["lot"].pk) == 15000
    assert services.delinquent_lots()
    writeoffs.approve(_propose(w), actor=w["board2"])
    assert services.past_due(w["lot"].pk) == 0
    assert services.delinquent_lots() == []
    with system_access("t"):
        case = CollectionCase.objects.get(pk=case.pk)
    assert case.state == "closed"
    event = AuditEvent.objects.filter(action="writeoff.approved").latest("id")
    assert event.metadata["case_closed"] is True


def test_the_owner_statement_shows_written_off_lines_and_never_the_proposal(client, w):
    wo = _propose(w, note="Discharged in Chapter 7 (test note)")
    client.force_login(w["owner"])
    assert client.get(reverse("writeoff_detail", args=[wo.pk])).status_code in (403, 404)
    assert client.get(reverse("writeoffs")).status_code == 403
    response = client.post(reverse("writeoff_action", args=[wo.pk, "approve"]))
    assert response.status_code in (403, 404)
    assert client.get(reverse("writeoff_new", args=[w["lot"].pk])).status_code == 403
    with system_access("t"):
        assert not WriteOff.objects.for_user(w["owner"]).exists()
    page = client.get(reverse("my_account")).content.decode()
    assert "Written off" not in page and "Chapter 7" not in page
    writeoffs.approve(wo, actor=w["board2"])
    page = client.get(reverse("my_account")).content.decode()
    assert "Written off: Pond fine" in page
    assert "Chapter 7" not in page and "Collection policy" not in page
    rows = services.statement_rows(services.owner_statement(w["lot"].pk, None))
    assert [r.description for r in rows][-2:] == [
        "Written off: Pond fine",
        "Written off: Gate fee",
    ]
    assert rows[-1].balance_cents == 0


def test_write_offs_and_written_off_charges_are_not_reversed_by_hand(w):
    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    off = _entries(kind=EntryKind.WRITE_OFF)[0]
    with pytest.raises(services.LedgerError, match="write-off page"):
        services.reverse_entry(off, reason="oops", actor=w["board"])
    with pytest.raises(services.LedgerError, match="written off by the board"):
        services.reverse_entry(w["fee"], reason="oops", actor=w["board"])


def test_rows_are_append_only(w):
    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    with pytest.raises(AppendOnlyError):
        wo.save()
    with system_access("t"):
        posting = WriteOffPosting.objects.first()
    with pytest.raises(AppendOnlyError):
        posting.delete()
    tables = set(append_only_tables())
    for t in (
        "ledger_writeoff",
        "ledger_writeoffcharge",
        "ledger_writeoffdecision",
        "ledger_writeoffposting",
        "ledger_writeoffrecovery",
    ):
        assert t in tables


# --- Recovery -------------------------------------------------------------------------------


def test_money_received_later_is_a_recovery_not_a_credit(w):
    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    rows = writeoffs.recover(
        wo, amount_cents=12500, received_on=TODAY, reference="2001", actor=w["manager"]
    )
    # Oldest write-off first: all of the first, part of the second.
    assert [r.amount_cents for r in rows] == [12000, 500]
    assert all(r.method == RecoveryMethod.EXPENSE for r in rows)  # same fiscal year
    assert services.balance(w["lot"].pk) == 0
    assert allocation.unapplied_credit(w["lot"].pk) == 0
    assert writeoffs.unrecovered_cents(wo) == 2500
    reinstated = _entries(kind=EntryKind.WRITE_OFF_RECOVERY)
    assert [allocation.charge_status(e) for e in reinstated] == ["paid", "paid"]
    lines = [x for x in accounting.journal_lines(TODAY, TODAY) if x.journal == "Owner write-offs"]
    taken_back = sum(x.credit for x in lines if x.account == "6800 Bad debt")
    assert taken_back == 12500
    with pytest.raises(writeoffs.WriteOffError, match="still written off"):
        writeoffs.recover(
            wo, amount_cents=2600, received_on=TODAY, reference="2002", actor=w["board"]
        )
    assert AuditEvent.objects.filter(action="writeoff.recovered").count() == 1


def test_credit_on_the_account_is_applied_only_by_the_board(w):
    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    services.record_payment(
        lot=w["lot"], amount_cents=4000, received_on=TODAY, reference="3001", actor=w["board"]
    )
    assert writeoffs.credit_available(wo) == 4000
    with pytest.raises(PermissionDenied):
        writeoffs.recover(wo, amount_cents=4000, from_credit=True, actor=w["manager"])
    with pytest.raises(writeoffs.WriteOffError, match="credit to apply"):
        writeoffs.recover(wo, amount_cents=5000, from_credit=True, actor=w["board"])
    writeoffs.recover(wo, amount_cents=4000, from_credit=True, actor=w["board"])
    assert writeoffs.credit_available(wo) == 0
    assert services.balance(w["lot"].pk) == 0
    assert writeoffs.unrecovered_cents(wo) == 11000


def test_a_recovery_of_an_earlier_years_write_off_is_income(w):
    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    with system_access("t"):
        posting = WriteOffPosting.objects.filter(write_off=wo).select_related("entry").first()
    next_year = periods.year_bounds(periods.fiscal_year_of(TODAY) + 1)[0]
    assert writeoffs._method(posting, next_year) == RecoveryMethod.INCOME
    assert writeoffs._method(posting, TODAY) == RecoveryMethod.EXPENSE


def test_lien_stays_until_the_written_off_debt_is_recovered(w):
    wo = _propose(w, lien="kept")
    assert not writeoffs.lien_stays(w["lot"].pk)  # not approved yet
    writeoffs.approve(wo, actor=w["board2"])
    assert writeoffs.lien_stays(w["lot"].pk)
    writeoffs.recover(wo, amount_cents=15000, received_on=TODAY, reference="4001", actor=w["board"])
    assert not writeoffs.lien_stays(w["lot"].pk)
    released = _propose(
        w,
        lot=w["other"],
        lien="release",
        charges=[
            services.post_charge(
                lot=w["other"], kind="other_charge", amount_cents=500, description="x", actor=SYSTEM
            ).pk
        ],
    )
    writeoffs.approve(released, actor=w["board2"])
    assert not writeoffs.lien_stays(w["other"].pk)


# --- Reports and pages ----------------------------------------------------------------------


def test_reports_and_tax_worksheet(w):
    from ledger.books import tax
    from reports.registry import REPORTS

    setup = AccountingSetup.get()
    setup.opening_cash_on = TODAY - datetime.timedelta(days=400)
    setup.save()
    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    writeoffs.recover(wo, amount_cents=1000, received_on=TODAY, reference="5001", actor=w["board"])
    year = periods.fiscal_year_of(TODAY)
    head, rows = REPORTS["write_offs"].build(year)
    assert head[0] == "Address" and head[-1] == "Lot number"
    assert [r[2] for r in rows].count("Written off") == 2
    totals = writeoffs.year_totals(year)
    assert (totals.written_off_cents, totals.recovered_cents) == (15000, 1000)
    sheet = tax.form_1120h(year)
    assert sheet["bad_debt_cents"] == 14000
    assert sheet["ninety"]["total_cents"] == 0  # a bad debt is not spending


def test_pages_for_board_manager_and_auditor(client, w):
    wo = _propose(w, note="Board facts")
    client.force_login(w["auditor"])
    assert client.get(reverse("writeoffs")).status_code == 200
    page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert "Board facts" in page and "Approve" not in page
    assert client.get(reverse("writeoff_new", args=[w["lot"].pk])).status_code == 403
    client.force_login(w["manager"])
    page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert "writeoff_action" not in page and "/do/approve/" not in page
    response = client.get(reverse("writeoff_new", args=[w["lot"].pk]))
    assert response.status_code == 200 and "Pond fine" not in response.content.decode()
    client.force_login(w["board"])
    lot_page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert "propose-writeoff" not in lot_page  # every open charge is already proposed
    client.force_login(w["board2"])
    page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert "/do/approve/" in page
    response = client.post(reverse("writeoff_action", args=[wo.pk, "approve"]))
    assert response.status_code == 302
    assert writeoffs.status(wo) == "approved"
    page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert "Record money received" in page


def test_proposing_through_the_page(client, w):
    client.force_login(w["board"])
    url = reverse("writeoff_new", args=[w["lot"].pk])
    page = client.get(url).content.decode()
    assert "Pond fine" in page and "Gate fee" in page
    response = client.post(
        url,
        {
            "charge": [w["fee2"].pk],
            "reason": "small",
            "citation": "Collection policy §6",
            "lien": "none",
            "note": "",
        },
    )
    assert response.status_code == 302
    with system_access("t"):
        wo = WriteOff.objects.get()
    assert wo.total_cents == 3000
    response = client.post(url, {"reason": "small", "citation": "", "lien": "none"})
    assert response.status_code == 400


def test_a_recovery_dated_before_the_write_off_is_refused(w):
    # BUG-008 (0.55.0 full check).
    import datetime

    wo = _propose(w)
    writeoffs.approve(wo, actor=w["board2"])
    with pytest.raises(writeoffs.WriteOffError, match="before the write-off was posted"):
        writeoffs.recover(
            wo,
            amount_cents=1000,
            received_on=TODAY - datetime.timedelta(days=3),
            reference="2009",
            actor=w["manager"],
        )


# --- Waiting on the board (owner report 2026-12-12) -------------------------------------------


def _waiting_titles(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user) if "write-off" in i.title]


def test_a_proposal_reaches_every_other_board_members_my_items(w):
    """Owner report 2026-12-12: "I proposed a write-off as a board member, but
    it doesn't appear ... in other Board Members' Dashboard or My items"."""
    wo = _propose(w)
    title = f"Approve or decline a $150.00 write-off on {w['lot'].label}"
    assert _waiting_titles(w["board2"]) == [title]
    assert _waiting_titles(w["board_owner"]) == [title]
    assert _waiting_titles(w["board"]) == []  # the proposer
    for other in ("manager", "auditor", "owner", "other_owner"):
        assert _waiting_titles(w[other]) == []  # never decides, or an owner
    from core.my_items import items_for

    item = next(i for i in items_for(w["board2"]) if i.title == title)
    assert item.url == reverse("writeoff_detail", args=[wo.pk])
    assert item.area == "Collections" and item.side == "board"
    assert item.decision == ("write_off", wo.pk) and "Proposed by " in item.detail
    from core import decisions

    rows = decisions.waiting(w["board2"])
    assert [r["kind"] for r in rows] == ["write_off"] and not rows[0]["batch"]
    assert decisions.waiting(w["board"]) == []
    writeoffs.approve(wo, actor=w["board2"])
    assert _waiting_titles(w["board_owner"]) == []


def test_the_manager_proposes_and_every_board_member_is_asked(w):
    wo = _propose(w, actor=w["manager"])
    for member in ("board", "board2", "board_owner"):
        assert len(_waiting_titles(w[member])) == 1
    writeoffs.decline(wo, note="Collect it", actor=w["board"])
    assert _waiting_titles(w["board2"]) == []


def test_a_proposal_on_a_board_members_own_home_skips_them(w):
    services.post_charge(
        lot=w["own_lot"], kind="other_charge", amount_cents=900, description="Gate fee",
        posted_on=TODAY - datetime.timedelta(days=90), actor=SYSTEM,
    )  # fmt: skip
    with system_access("t"):
        charge = LedgerEntry.objects.filter(lot=w["own_lot"]).first()
    _propose(w, lot=w["own_lot"], charges=[charge.pk], actor=w["board"])
    assert _waiting_titles(w["board_owner"]) == []  # their own home (D65)
    assert len(_waiting_titles(w["board2"])) == 1


def test_the_proposal_shows_on_the_other_board_members_dashboard(w, client):
    _propose(w)
    client.force_login(w["board2"])
    page = client.get(reverse("home")).content.decode()
    assert "write-off on" in page
    client.force_login(w["board"])
    page = client.get(reverse("home")).content.decode()
    assert "Approve or decline a $150.00 write-off" not in page


def test_the_proposer_sees_waiting_not_an_approve_button(w, client):
    """Owner report 2026-12-12: the proposer never sees an Approve button the
    service then refuses; they see "Waiting for another board member" and
    may withdraw it."""
    wo = _propose(w)
    client.force_login(w["board"])
    page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert 'data-testid="writeoff-waiting-other"' in page
    assert "Waiting for another board member." in page
    assert "/do/approve/" not in page
    assert 'data-testid="writeoff-decline"' in page and "Withdraw" in page
    response = client.post(
        reverse("writeoff_action", args=[wo.pk, "decline"]), {"note": "Paid in the end"}
    )
    assert response.status_code == 302 and writeoffs.status(wo) == "declined"


def test_another_board_member_still_sees_approve_and_no_waiting_note(w, client):
    wo = _propose(w)
    client.force_login(w["board2"])
    page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert "/do/approve/" in page and "writeoff-waiting-other" not in page
    assert "Withdraw" not in page


@pytest.mark.parametrize("how", ["rule_one", "setup_mode", "sole_board"])
def test_the_proposer_sees_approve_when_they_may_finish_alone(w, client, how):
    from unittest import mock

    from core import approval_rules, setup_mode, sole_board

    wo = _propose(w)
    patches = {
        "rule_one": mock.patch.object(approval_rules, "starter_may_approve", return_value=True),
        "setup_mode": mock.patch.object(setup_mode, "on", return_value=True),
        "sole_board": mock.patch.object(sole_board, "applies", return_value=True),
    }
    client.force_login(w["board"])
    with patches[how]:
        page = client.get(reverse("writeoff_detail", args=[wo.pk])).content.decode()
    assert "/do/approve/" in page and "writeoff-waiting-other" not in page
    assert 'data-testid="writeoff-proposer-note"' in page
