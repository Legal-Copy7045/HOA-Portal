"""Financial controls (0.55.0): the bank signers register with the turnover
reminder, checks needing two signatures, the Declaration's cap on a yearly
assessment increase (owners' vote linked before adoption), and the
segregation-of-duties view."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import BoardSeat, CommunityProfile, Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import dues_cap, duties, signers
from ledger import services as ledger
from ledger.models import BankConnection, Budget
from ledger.models_controls import AssessmentIncreaseApproval, BankSignerEvent, CheckSignature
from ledger.tests.test_disbursements import (
    _approved_refund,
    w,  # noqa: F401  (the disbursement fixture)
)
from operations import services as ops
from operations import vendor_checks as vc
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory, Vendor

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _rule(key, value, citation="Declaration §8.3 (test)"):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


def _person(user) -> Person:
    with system_access("t"):
        return Person.objects.get(user=user)


@pytest.fixture
def c():
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    owner = make_member(lots=[LotFactory(street_address="2 Alpha Way")])
    conn = BankConnection.objects.create(
        provider="file", display_name="Operating checking", created_by=board
    )
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "owner": owner,
        "conn": conn,
    }


def _add(c, who, actor="board", **kw):
    kw.setdefault("resolution_ref", "Resolution 2026-21")
    kw.setdefault("on", TODAY)
    return signers.add(c["conn"], person_id=_person(c[who]).pk, actor=c[actor], **kw)


# --- Bank signers register -------------------------------------------------------------------


def test_signers_are_board_members_added_and_removed_by_resolution(c):
    pid = _person(c["board2"]).pk
    with pytest.raises(signers.SignerError, match="resolution"):
        _add(c, "board2", resolution_ref="")
    with pytest.raises(signers.SignerError, match="board seat"):
        _add(c, "owner")
    with pytest.raises(signers.SignerError, match="future"):
        _add(c, "board2", on=TODAY + datetime.timedelta(days=1))
    added = _add(c, "board2")
    assert added.capacity == "Board member"
    with pytest.raises(signers.SignerError, match="already a signer"):
        _add(c, "board2")
    assert [s.person_id for s in signers.current()[c["conn"].pk]] == [pid]
    with pytest.raises(signers.SignerError, match="before the date"):
        signers.remove(
            c["conn"],
            person_id=pid,
            on=TODAY - datetime.timedelta(days=1),
            resolution_ref="Resolution 2026-30",
            actor=c["board"],
        )
    signers.remove(
        c["conn"], person_id=pid, on=TODAY, resolution_ref="Resolution 2026-30", actor=c["board"]
    )
    assert signers.current() == {}
    assert [e.change for e in signers.history(c["conn"].pk)] == ["removed", "added"]
    # Append-only: the model refuses edits and deletes.
    with pytest.raises(AppendOnlyError):
        added.save()
    with pytest.raises(AppendOnlyError):
        BankSignerEvent.objects.unscoped("test").filter(pk=added.pk).delete()
    # Audit: ids and dates only, never names.
    events = AuditEvent.objects.filter(action__startswith="signers.")
    assert {e.action for e in events} == {"signers.added", "signers.removed"}
    for e in events:
        assert set(e.metadata) <= {"connection_id", "person_id", "event_id", "on"}


def test_the_capacity_is_the_office_held(c):
    community.record_office(
        person=_person(c["board"]), office="treasurer", start_date=days_ago(30), actor=SYSTEM
    )
    assert _add(c, "board").capacity == "Treasurer"


def test_only_the_board_records_signers(c):
    for who in ("manager", "auditor", "owner"):
        with pytest.raises(PermissionDenied):
            _add(c, "board2", actor=who)


def test_signers_page_access_and_form(client, c):
    _add(c, "board2")
    client.force_login(c["owner"])
    assert client.get(reverse("bank_signers")).status_code == 403
    for who in ("manager", "auditor"):
        client.force_login(c[who])
        page = client.get(reverse("bank_signers"))
        assert page.status_code == 200
        assert (
            b"Operating checking" in page.content
            and b'data-testid="signer-form"' not in page.content
        )
        assert client.post(reverse("bank_signers"), {}).status_code == 403
    client.force_login(c["board"])
    page = client.get(reverse("bank_signers"))
    assert b'data-testid="signer-form"' in page.content
    resp = client.post(
        reverse("bank_signers"),
        {
            "connection": c["conn"].pk,
            "action": "add",
            "person": _person(c["board"]).pk,
            "on": TODAY.isoformat(),
            "resolution_ref": "Resolution 2026-22",
        },
    )
    assert resp.status_code == 302
    assert len(signers.current()[c["conn"].pk]) == 2
    refused = client.post(
        reverse("bank_signers"),
        {
            "connection": c["conn"].pk,
            "action": "add",
            "person": _person(c["owner"]).pk,
            "on": TODAY.isoformat(),
            "resolution_ref": "R",
        },
    )
    assert refused.status_code == 400


def test_a_signer_who_leaves_the_board_is_a_my_item_until_removed(client, c):
    from core.my_items import items_for

    _add(c, "board2")
    assert not [i for i in items_for(c["board"]) if "Update the bank" in i.title]
    with system_access("t"):
        seat = BoardSeat.objects.get(person__user=c["board2"])
    community.end_board_seat(seat, reason="resigned", ended_on=TODAY, actor=SYSTEM)
    items = [i for i in items_for(c["board"]) if "Update the bank" in i.title]
    assert len(items) == 1 and items[0].url == reverse("bank_signers")
    assert signers.off_board_signers()
    client.force_login(c["board"])
    assert b'data-testid="off-board-signers"' in client.get(reverse("bank_signers")).content
    signers.remove(
        c["conn"],
        person_id=_person(c["board2"]).pk,
        on=TODAY,
        resolution_ref="Resolution 2026-31",
        actor=c["board"],
    )
    assert not [i for i in items_for(c["board"]) if "Update the bank" in i.title]


# --- Two signatures ---------------------------------------------------------------------------


def _invoice(c, amount, number="INV-1"):
    category = ExpenseCategory.objects.get_or_create(code="5400", name="Supplies")[0]
    vendor = Vendor.objects.get_or_create(name="Pond Co", address="5 Water Lane\nTown, PA 17000")[0]
    inv = ops.create_invoice(
        vendor=vendor,
        number=number,
        invoice_date=TODAY - datetime.timedelta(days=5),
        amount_cents=amount,
        category=category,
        actor=c["manager"],
    )
    ops.INVOICE.apply(inv, "submit", actor=c["manager"])
    attach_sample_invoice(inv, c["manager"])  # a clean file before approval (D150)
    ops.approve(inv, actor=c["board2"])
    inv.refresh_from_db()
    return inv


def test_vendor_checks_at_the_rule_need_two_signers(c):
    _rule("checks.two_signatures_cents", "25000", "Board resolution 2026-07")
    big = _invoice(c, 30000)
    data = vc.checks_pdf([big.pk], on=TODAY, actor=c["manager"])
    assert "TWO SIGNATURES REQUIRED" in pdf_text(data)
    with pytest.raises(vc.VendorCheckError, match="needs two signatures"):
        vc.issue([big.pk], first_number="1001", issued_on=TODAY, actor=c["manager"])
    board, board2 = _person(c["board"]).pk, _person(c["board2"]).pk
    with pytest.raises(vc.VendorCheckError, match="current signer"):
        vc.issue(
            [big.pk],
            first_number="1001",
            issued_on=TODAY,
            signers=[board, board2],
            actor=c["manager"],
        )
    _add(c, "board")
    _add(c, "board2")
    with pytest.raises(vc.VendorCheckError, match="needs two signatures"):
        vc.issue(
            [big.pk],
            first_number="1001",
            issued_on=TODAY,
            signers=[board, board],
            actor=c["manager"],
        )
    (check,) = vc.issue(
        [big.pk],
        first_number="1001",
        issued_on=TODAY,
        signers=[board, str(board2)],
        actor=c["manager"],
    )
    rows = CheckSignature.objects.unscoped("test").filter(check_kind="vendor", check_id=check.pk)
    assert {r.person_id for r in rows} == {board, board2}
    assert all(r.two_required and "2026-07" in r.rule_citation for r in rows)
    assert signers.signed_by("vendor", [check.pk])[check.pk]
    # Below the rule one signature, or none recorded, is enough.
    small = _invoice(c, 10000, number="INV-2")
    assert "TWO SIGNATURES" not in pdf_text(vc.checks_pdf([small.pk], on=TODAY, actor=c["manager"]))
    vc.issue([small.pk], first_number="1002", issued_on=TODAY, actor=c["manager"])
    with pytest.raises(AppendOnlyError):
        rows.first().delete()


def test_vendor_checks_page_shows_signers_and_the_rule(client, c):
    _rule("checks.two_signatures_cents", "25000")
    _invoice(c, 30000)
    _add(c, "board")
    client.force_login(c["manager"])
    page = client.get(reverse("vendor_checks")).content.decode()
    assert 'data-testid="two-signatures"' in page and 'name="signer"' in page
    assert "Two signatures required" in page


def test_nobody_signs_a_check_that_pays_them(c):
    _add(c, "board")
    pid = _person(c["board"]).pk
    with pytest.raises(signers.SignerError, match="pays them"):
        signers.check_signers([100], [pid], payee_person_ids={pid})


def test_no_rule_means_signatures_are_optional(c):
    choice = signers.check_signers([10_000_000], [])
    assert choice.person_ids == [] and not choice.two_required


def test_refund_checks_at_the_rule_need_two_signers(w):  # noqa: F811
    _rule("checks.two_signatures_cents", "10000")
    _old, batch = _approved_refund(w)  # $123.45
    conn = BankConnection.objects.create(provider="file", display_name="Ops", created_by=w["board"])
    from ledger import disbursements as disb

    assert "TWO SIGNATURES REQUIRED" in pdf_text(
        disb.checks_pdf(batch, on=TODAY, actor=w["manager"])
    )
    with pytest.raises(disb.DisbursementError, match="needs two signatures"):
        disb.issue_checks(batch, first_number="2001", issued_on=TODAY, actor=w["manager"])
    ids = []
    for who in ("board", "board_owner"):
        pid = _person(w[who]).pk
        signers.add(conn, person_id=pid, on=TODAY, resolution_ref="R-1", actor=w["board"])
        ids.append(pid)
    (check,) = disb.issue_checks(
        batch, first_number="2001", issued_on=TODAY, signers=ids, actor=w["manager"]
    )
    assert (
        CheckSignature.objects.unscoped("test")
        .filter(check_kind="disbursement", check_id=check.pk)
        .count()
        == 2
    )


# --- Assessment increase cap ------------------------------------------------------------------


def test_cap_check_is_integer_math_and_empty_means_no_cap():
    assert not dues_cap.check(10000, 99999).over  # no rule
    _rule("assessment.max_increase_bp", "500")
    within = dues_cap.check(10000, 10500)
    assert within.max_cents == 10500 and not within.over
    over = dues_cap.check(10000, 10501)
    assert over.over and over.increase_bp == 501
    assert "5%" in over.message and "Declaration §8.3" in over.message
    assert not dues_cap.check(None, 50000).over and not dues_cap.check(0, 50000).over
    assert not dues_cap.check(10000, 9000).over  # a decrease


@pytest.fixture
def b():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    lots = [LotFactory(street_address=f"{n} Bravo Way") for n in range(2, 6)]
    owners = [make_member(lots=[lot]) for lot in lots]
    grounds = ExpenseCategory.objects.create(code="5100", name="Grounds")
    budget = ledger.create_budget(fiscal_year=2027, actor=board)
    # Five homes: $12,000 a year is $200.00 a month per home.
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1200000,
        income_source="assessments",
        actor=board,
    )
    ledger.add_line(
        budget,
        kind="expense",
        name="Grounds",
        annual_cents=1200000,
        category=grounds,
        actor=board,
    )
    _rule("dues.monthly_cents", "15000", "Resolution adopting the 2026 budget")
    _rule("assessment.max_increase_bp", "1000")
    return {"board": board, "owners": owners, "lots": lots, "budget": budget}


def _vote(b, *, yes, no, title="Raise the monthly assessment to $200.00", **kw):
    from governance.models import Ballot, Vote, VoteOption

    fields = {"quorum_percent": 50, "pass_percent": 50, "eligible_lots": 4, "kind": "formal"}  # nosec B105 - a vote's pass percent
    fields.update(kw)
    vote = Vote.objects.create(title=title, status="closed", created_by=b["board"], **fields)
    options = [
        VoteOption.objects.create(vote=vote, label=lbl, position=i)
        for i, lbl in enumerate(("Yes", "No"))
    ]
    for user, lot, option in zip(
        b["owners"], b["lots"], [options[0]] * yes + [options[1]] * no, strict=False
    ):
        Ballot.objects.create(vote=vote, option=option, person=user.person, lot=lot, cast_by=user)
    return vote


def test_adoption_over_the_cap_needs_the_owners_vote(b):
    budget = b["budget"]
    cap = dues_cap.budget_check(budget)
    assert (cap.old_cents, cap.new_cents, cap.max_cents) == (15000, 20000, 16500) and cap.over
    with pytest.raises(ledger.LedgerError, match="Link the owners' vote"):
        ledger.adopt_budget(budget, actor=b["board"])
    assert AuditEvent.objects.filter(
        action="budget.increase_over_cap_refused", outcome="denied"
    ).exists()
    err = dues_cap.CapError
    with pytest.raises(err, match="did not approve"):
        dues_cap.link_vote(budget, _vote(b, yes=1, no=3), actor=b["board"])
    with pytest.raises(err, match="quorum"):
        dues_cap.link_vote(budget, _vote(b, yes=1, no=0), actor=b["board"])
    with pytest.raises(err, match="names the new monthly"):
        dues_cap.link_vote(
            budget, _vote(b, yes=4, no=0, title="Raise it to $250.00"), actor=b["board"]
        )
    with pytest.raises(err, match="formal"):
        dues_cap.link_vote(budget, _vote(b, yes=4, no=0, kind="informal"), actor=b["board"])
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(PermissionDenied):
        dues_cap.link_vote(budget, _vote(b, yes=3, no=1), actor=manager)
    approval = dues_cap.link_vote(budget, _vote(b, yes=3, no=1), actor=b["board"])
    assert (approval.old_cents, approval.new_cents, approval.cap_bp) == (15000, 20000, 1000)
    with pytest.raises(AppendOnlyError):
        approval.delete()
    ledger.adopt_budget(budget, actor=b["board"])
    budget.refresh_from_db()
    assert budget.status == "adopted"


def test_a_linked_vote_holds_only_for_the_amounts_it_named(b):
    budget = b["budget"]
    dues_cap.link_vote(budget, _vote(b, yes=3, no=1), actor=b["board"])
    # The amount adoption schedules follows the need (BUG-003, 0.55.0 full
    # check): a larger expense raises it to $210.00.
    from ledger import budget_versions

    for line in budget.lines.all():
        budget_versions.save_line(line, annual_cents=1260000, actor=b["board"])
    assert dues_cap.approval_for(Budget.objects.get(pk=budget.pk)) is None
    assert "Link the owners' vote" in dues_cap.adoption_problem(budget)


def test_within_the_cap_or_no_cap_adopts_as_before(b):
    _rule("assessment.max_increase_bp", "5000")  # 50%
    assert dues_cap.adoption_problem(b["budget"]) == ""
    _rule("assessment.max_increase_bp", "")
    assert not dues_cap.budget_check(b["budget"]).over
    assert not AssessmentIncreaseApproval.objects.exists()


def test_budget_page_shows_the_cap_and_links_the_vote(client, b):
    budget = b["budget"]
    vote = _vote(b, yes=3, no=1)
    client.force_login(b["board"])
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="increase-cap"' in page and 'data-testid="link-increase-vote"' in page
    # Sending it for board approval is refused while over the cap.
    resp = client.post(reverse("budget_detail", args=[budget.pk]), {"adopt": "1"}, follow=True)
    assert "Link the owners" in resp.content.decode()
    client.post(
        reverse("budget_action", args=[budget.pk]),
        {"action": "link_increase_vote", "vote": vote.pk},
    )
    assert AssessmentIncreaseApproval.objects.filter(budget=budget, vote=vote).exists()
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert "Owners approved" in page
    client.force_login(b["owners"][0])
    resp = client.post(
        reverse("budget_action", args=[budget.pk]),
        {"action": "link_increase_vote", "vote": vote.pk},
    )
    assert resp.status_code == 403


# --- Segregation of duties --------------------------------------------------------------------


def test_duties_view_flags_a_treasurer_who_approves_and_reconciles(client, c):
    community.record_office(
        person=_person(c["board"]), office="treasurer", start_date=days_ago(30), actor=SYSTEM
    )
    _add(c, "board")
    for action in ("invoice.approval_given", "accounting.reconciled"):
        AuditEvent.objects.create(action=action, actor_type="user", actor=c["board"])
    view = duties.build()
    by_name = {r.person_id: r for r in view["rows"]}
    treasurer = by_name[_person(c["board"]).pk]
    assert "Treasurer" in treasurer.holds and treasurer.can["sign"]
    assert treasurer.did["approve"] == 1 and treasurer.did["reconcile"] == 1
    assert treasurer.tone == "danger" and treasurer in view["did_both"]
    pair = next(x for x in treasurer.conflicts if x["first"] == "Approve")
    assert pair["second"] == "Reconcile" and pair["did_both"]
    manager = by_name[_person(c["manager"]).pk]
    assert manager.can["enter"] and manager.can["reconcile"] and not manager.can["approve"]
    assert manager.tone == "warning"
    auditor = by_name[_person(c["auditor"]).pk]
    assert not any(auditor.can.values()) and auditor.tone == "success"
    # The enter + approve pair names the control the code enforces.
    board2 = by_name[_person(c["board2"]).pk]
    assert any(x["control"] for x in board2.conflicts if x["second"] == "Approve")
    assert not any(r.person_id == _person(c["owner"]).pk for r in view["rows"])


def test_duties_page_is_for_the_board_and_auditor_only(client, c):
    for who, code in (("board", 200), ("auditor", 200), ("manager", 403), ("owner", 403)):
        client.force_login(c[who])
        assert client.get(reverse("finance_duties")).status_code == code, who
    client.force_login(c["auditor"])
    page = client.get(reverse("finance_duties")).content.decode()
    assert 'data-testid="duties-table"' in page and 'data-testid="controls"' in page


def test_every_duty_action_is_in_the_policy():
    from core import policy

    for d in duties.DUTIES:
        for a in d.actions:
            assert a in policy.PERMISSIONS, a


def test_the_check_form_shows_the_two_signature_citation_as_text(c):
    """0.93.0 review SEC-001: the field template prints help text as HTML, so
    the board's citation is escaped where the help text is built."""
    from ledger.disbursement_views import IssueForm

    _rule("checks.two_signatures_cents", "25000", '<a href="https://example.com">Resolution</a>')
    html = str(IssueForm()["signer2"].help_text)
    assert "<a " not in html and "&lt;a href=" in html
