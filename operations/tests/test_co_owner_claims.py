"""A board member who owns a home together with the claimant leaves the claim to
another board member who can do it (D-CLAIM-DUTIES, 2026-12-25), and the claim
leftovers of 0.188.0 (#742)."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import BoardSeat
from core import decisions
from core.scoping import system_access
from core.tests.test_sole_board import fresh
from ledger import services as ledger
from operations import claim_credit as cc
from operations import claim_requests as cr
from operations import register
from operations import reimbursements as rb
from operations import vendor_checks as vc
from operations.models import InvoicePayment
from operations.tests.test_claim_credit import (  # noqa: F401
    CENTS,
    _account,
    _ask,
    _claim,
    _credit,
    _credited,
    w,
)
from operations.tests.test_claim_requests import _decide, _request, tools  # noqa: F401

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
WORDS = "own a home together with the claimant"


def _off_the_board(*users):
    with system_access("t"):
        BoardSeat.objects.filter(person__user__in=users).update(
            ended_on=TODAY - datetime.timedelta(days=1), end_reason="term_expired"
        )


def _refusals():
    return AuditEvent.objects.filter(action="policy.own_matter_refused").count()


def _transfer(w, claim, who):  # noqa: F811
    return rb.pay_by_transfer(claim, paid_on=TODAY, reference="T-1", actor=getattr(w, who))


def _check(w, claim, who="board2", number="7001"):  # noqa: F811
    invoice = rb.state(claim)["invoice"]
    return vc.issue([invoice.pk], first_number=number, issued_on=TODAY, actor=getattr(w, who))[0]


def test_a_co_owner_leaves_every_step_to_another_board_member(w):  # noqa: F811
    claim = _claim(w, who="member", approve=False)
    steps = [
        lambda: rb.approve(claim, actor=w.spouse),
        lambda: rb.decline(claim, note="No", actor=w.spouse),
        lambda: rb.change_line(claim, w.category.pk, actor=w.spouse),
    ]
    for n, step in enumerate(steps, 1):
        with pytest.raises(rb.ReimbursementError, match=WORDS):
            step()
        assert _refusals() == n
    rb.approve(claim, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match=WORDS):
        _transfer(w, claim, "spouse")
    with pytest.raises(vc.VendorCheckError, match=WORDS):
        _check(w, claim, "spouse")
    assert _refusals() == 5
    check = _check(w, claim)
    with pytest.raises(vc.VendorCheckError, match=WORDS):
        vc.void_check(check, reason="Lost", actor=w.spouse)
    assert _refusals() == 6
    assert rb.state(claim)["status"] == "paid"


def test_with_nobody_else_the_co_owner_takes_the_step(w):  # noqa: F811
    claim = _claim(w, who="member", approve=False)
    _off_the_board(w.steve, w.board2, w.renter)
    rb.approve(claim, actor=w.spouse, request=fresh(w.spouse))
    _transfer(w, claim, "spouse")
    assert rb.state(claim)["status"] == "paid"


@pytest.mark.parametrize("why", ["inactive", "no second factor"])
def test_a_member_who_cant_sign_in_is_nobody_else(w, why):  # noqa: F811
    from allauth.mfa.models import Authenticator

    claim = _claim(w, who="member", approve=False)
    _off_the_board(w.steve, w.renter)
    assert rb.co_owner_waits(w.spouse, claim)
    if why == "inactive":
        w.board2.is_active = False
        w.board2.save()
    else:
        Authenticator.objects.filter(user=w.board2).delete()
    assert not rb.co_owner_waits(w.spouse, claim)
    rb.approve(claim, actor=w.spouse)


def test_a_co_owner_gives_the_second_approval_only_when_nobody_else_can(w):  # noqa: F811
    claim = _claim(w, who="member", cents=600_000, approve=False)
    assert claim.required_approvals == 2
    _off_the_board(w.renter)
    rb.approve(claim, actor=w.board2)
    with pytest.raises(rb.ReimbursementError, match=WORDS):  # steve can
        rb.approve(claim, actor=w.spouse)
    _off_the_board(w.steve)
    rb.approve(claim, actor=w.spouse)
    assert rb.state(claim)["status"] == "approved"


def test_a_former_co_owner_and_a_neighbor_are_not_held_back(w):  # noqa: F811
    from community.models import Ownership

    claim = _claim(w, who="member", approve=False)
    assert not rb.co_owner_waits(w.board2, claim)
    with system_access("t"):
        Ownership.objects.filter(person__user=w.spouse).update(
            end_date=TODAY - datetime.timedelta(days=1)
        )
    rb.approve(claim, actor=w.spouse)


def test_a_request_with_several_items_waits_the_same_way(w, tools):  # noqa: F811
    req = _request(w, tools, who="member", cents=(300_000, 200_000, 100_000))
    with pytest.raises(rb.ReimbursementError, match=WORDS):
        _decide(w, req, who="spouse")
    _off_the_board(w.renter, w.steve)
    # board2 declined the first item and approved the rest: they are done with it.
    _decide(w, req, declined=(0,))
    _decide(w, req, who="spouse")
    assert cr.state(req)["status"] == "approved"
    pay = {"paid_on": TODAY, "reference": "T-1", "cents": 300_000}
    with pytest.raises(rb.ReimbursementError, match=WORDS):  # paying it, board2 still can
        cr.pay_by_transfer(req, actor=w.spouse, **pay)
    cr.pay_by_transfer(req, actor=w.board2, **pay)


def test_a_co_owner_credits_no_other_home_of_the_claimant(w):  # noqa: F811
    from community import services as community
    from community.tests.factories import LotFactory
    from core.policy import SYSTEM

    other = LotFactory(street_address="9 Alpha Way")
    community.record_ownership(person=w.member.person, lot=other, start_date=TODAY, actor=SYSTEM)
    claim = _claim(w, who="member")
    _ask(w, claim, who="member", lot=other)
    with pytest.raises(rb.ReimbursementError, match=WORDS):
        _credit(w, claim, who="spouse")
    _off_the_board(w.steve, w.renter, w.board2)
    _credit(w, claim, who="spouse")


@pytest.mark.parametrize("several", [False, True])
def test_the_pages_and_my_items_say_so(client, w, tools, several):  # noqa: F811
    if several:
        req = _request(w, tools, who="member")
        url = reverse("reimbursement_request", args=[req.pk])
    else:
        claim = _claim(w, who="member", approve=False)
        url = reverse("reimbursement_detail", args=[claim.pk])
    client.force_login(w.spouse)
    page = client.get(url).content.decode()
    assert WORDS in page and "<h2>Decision</h2>" not in page
    assert not [i for i in rb.board_items(w.spouse) if "Approve a reimb" in i.title]
    assert [i for i in rb.board_items(w.board2) if "Approve a reimb" in i.title]
    assert WORDS in str(decisions.recused(w.spouse))
    if several:
        _decide(w, req)
    else:
        rb.approve(claim, actor=w.board2)
    page = client.get(url).content.decode()
    assert page.count(WORDS) == 1 and "Record bank transfer" not in page
    assert not rb.board_items(w.spouse) and rb.board_items(w.board2)
    [payable] = vc.payables(w.spouse)
    assert WORDS in payable.refusal


# --- Leftovers of 0.188.0 (#742) ----------------------------------------------------------------


@pytest.mark.parametrize("several", [False, True])
def test_the_claimant_hears_their_check_was_voided(
    w,  # noqa: F811
    tools,  # noqa: F811
    several,
    django_capture_on_commit_callbacks,
):
    if several:
        req = _request(w, tools)
        _decide(w, req)
        claim = cr.items(req)[0]
    else:
        claim = _claim(w)
    check = _check(w, claim)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        vc.void_check(check, reason="Lost in the mail", actor=w.board2)
    [sent] = [m for m in mail.outbox if m.to == [w.steve.email]]
    assert "check voided" in sent.subject
    for words in ("#7001", "voided", "owed to you again", "Lost in the mail"):
        assert words in sent.body
    path = "reimbursement_request" if several else "reimbursement_detail"
    assert reverse(path, args=[req.pk if several else claim.pk]) in sent.body


@pytest.mark.parametrize("several", [False, True])
def test_no_transfer_form_while_a_printed_check_is_open(client, w, tools, several):  # noqa: F811
    if several:
        req = _request(w, tools)
        _decide(w, req)
        url = reverse("reimbursement_request", args=[req.pk])
    else:
        url = reverse("reimbursement_detail", args=[_claim(w).pk])
    client.force_login(w.board2)
    assert "Record bank transfer" in client.get(url).content.decode()
    [payable] = vc.payables(w.board2)
    vc.checks_pdf([payable.invoice.pk], on=TODAY, actor=w.board2)
    page = client.get(url).content.decode()
    assert 'data-testid="transfer-waits"' in page and "Record bank transfer" not in page


def test_no_credit_is_asked_for_a_claim_paid_meanwhile(w, monkeypatch):  # noqa: F811
    claim = _claim(w)
    real = cc.refuse_printed

    def paid_first(invoice, *args):
        monkeypatch.setattr(cc, "refuse_printed", real)
        _check(w, claim)
        real(invoice, *args)

    monkeypatch.setattr(cc, "refuse_printed", paid_first)
    with pytest.raises(rb.ReimbursementError, match="not paid yet"):
        _ask(w, claim)
    assert cc.asked(claim) is None


def test_an_owner_of_the_account_a_credit_was_moved_to_never_signs(w):  # noqa: F811
    from community.models import Account, Ownership

    row = _credited(w)[1]
    with system_access("t"):
        second = Account.objects.create(
            lot=w.home,
            number=f"{w.home.pk}-S2",
            opened_on=TODAY - datetime.timedelta(days=400),
            closed_on=TODAY - datetime.timedelta(days=300),
        ).pk
        Ownership.objects.create(
            lot=w.home,
            person=w.renter.person,
            account_id=second,
            start_date=TODAY - datetime.timedelta(days=400),
            end_date=TODAY - datetime.timedelta(days=300),
        )
    rows = list(InvoicePayment.objects.all())
    assert not register._pays_signer(rows, w.renter)
    ledger.reassign_entry(row.entry, account_id=second, reason="Asked", actor=w.board2)
    assert register._pays_signer(rows, w.renter)
    assert not register._pays_signer(rows, w.board2)


# --- A step the board left to certain offices is judged as the step itself is -------------------


def _reserved(w, action):  # noqa: F811
    """``action`` is the Treasurer's (a co-owner) and the President's (the claimant)."""
    from community import services as community
    from community.models import Office, OfficeHolding, SeatType
    from core import policy
    from core.models import BoardPermissionMatrix

    community.record_board_seat(
        person=w.member.person,
        seat_type=SeatType.OWNER_ELECTED,
        term_start=TODAY - datetime.timedelta(days=9),
        actor=policy.SYSTEM,
    )
    with system_access("t"):
        for who, office in ((w.spouse, Office.TREASURER), (w.member, Office.PRESIDENT)):
            OfficeHolding.objects.create(person=who.person, office=office, start_date=TODAY)
    BoardPermissionMatrix.objects.create(narrowed={action: ["treasurer", "president"]})
    policy.invalidate_roles()


def test_a_check_only_the_co_owner_may_void_is_voided(w):  # noqa: F811
    claim = _claim(w, who="member")
    check = _check(w, claim)
    _reserved(w, "vendor_check.void")
    vc.void_check(check, reason="Lost", actor=w.spouse)
    assert rb.state(claim)["status"] == "approved"


@pytest.mark.parametrize("several", [False, True])
def test_a_credit_only_the_co_owner_may_give_is_given_and_undone(w, tools, several):  # noqa: F811
    from community import services as community
    from community.tests.factories import LotFactory
    from core.policy import SYSTEM

    other = LotFactory(street_address="9 Alpha Way")
    community.record_ownership(person=w.member.person, lot=other, start_date=TODAY, actor=SYSTEM)
    if several:
        req = _request(w, tools, who="member")
        _decide(w, req)
        claims = cr.items(req)
        account_id = _account(other)
        [home] = [h for h in cc.homes(claims[0]) if h.account_id == account_id]
        cents = cr.state(req)["owed_cents"]
        cr.ask_credit(req, account_id=account_id, agreed=cc.agreement(home, cents), actor=w.member)
    else:
        claim = _claim(w, who="member")
        _ask(w, claim, who="member", lot=other)
    _reserved(w, "ledger.credit_owner")
    if several:
        choice = next(row for c in claims if (row := cc.asked(c)))
        cr.credit(req, choice_id=choice.pk, cents=cents, actor=w.spouse)
        cr.undo_credit(
            req, credit_id=cr.standing_credits(req)[0].pk, reason="Wrong", actor=w.spouse
        )
        assert not cr.standing_credits(req)
    else:
        row = _credit(w, claim, who="spouse")
        cc.undo(claim, credit_id=row.pk, reason="Wrong", actor=w.spouse)
        assert cc.standing(claim) is None


def test_a_request_only_the_co_owner_may_decide_is_decided_whole(w, tools):  # noqa: F811
    req = _request(w, tools, who="member")
    _reserved(w, "reimbursement.approve")
    _decide(w, req, who="spouse", declined=(1,))
    assert cr.state(req)["status"] == "approved"


def test_declining_is_never_left_to_someone_who_may_only_approve(w):  # noqa: F811
    claim = _claim(w, who="member", cents=600_000, approve=False)
    rb.approve(claim, actor=w.board2)
    _reserved(w, "reimbursement.approve")
    with pytest.raises(rb.ReimbursementError, match=WORDS):  # others give the second approval
        rb.approve(claim, actor=w.spouse)
    rb.decline(claim, note="Not ours", actor=w.spouse)
    assert rb.state(claim)["status"] == "declined"


def test_declining_an_item_is_never_left_to_someone_who_may_only_approve(w, tools):  # noqa: F811
    req = _request(w, tools, who="member", cents=(400_000, 200_000))
    _decide(w, req)
    assert cr.state(req)["status"] == "awaiting"
    _reserved(w, "reimbursement.approve")
    with pytest.raises(rb.ReimbursementError, match=WORDS):
        _decide(w, req, who="spouse")
    _decide(w, req, who="spouse", declined=(1,))
    assert rb.state(cr.items(req)[1])["status"] == "declined"
