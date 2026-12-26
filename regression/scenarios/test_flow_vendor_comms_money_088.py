"""End-to-end hand-offs for vendors, owner notices and money going out (owner
2026-12-08, 0.88.0: "I want to make sure the process flows end-to-end not just
each step in a unit test").

Each flow walks a multi-person process through the pages, one actor at a time,
with a manager serving and with none (D188). After every step
``flows.handed_to`` checks exactly who has it waiting in My items (the next
actors, who also open it) and that nobody else does.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import flows as F

pytestmark = pytest.mark.django_db

MANAGER = pytest.mark.parametrize("manager", [True, False], ids=["manager", "no_manager"])


def _sys():
    from core.scoping import system_access

    return system_access("flow: vendors, notices, money")


# --- Vendor onboarding: invite -> the vendor's form -> board approval(s) -> active ----------


@pytest.mark.scenario("flow.vendor_onboarding")
@MANAGER
def test_flow_a_vendor_from_invitation_to_active(world, as_, effects, settings, manager):
    from operations import vendor_onboarding as vo
    from operations.models import RoundStatus, Vendor
    from operations.tests.vendor_helpers import enable, fill_and_submit, send_open_link

    enable(settings)  # the test-only vendor document key
    F.setup(world, manager)
    inviter = F.first_staff(manager)

    # 1. The manager (with none, the treasurer) invites the vendor.
    response = as_(inviter).post(
        reverse("vendor_onboarding_invite"),
        {
            "name": "Creek Masonry (flow)",
            "email": "masonry.flow@vendor.example",
            "services": "Stone walls",
            "vendor_type": "contractor",
        },
    )
    assert response.status_code == 302
    with _sys():
        vendor = Vendor.objects.get(name="Creek Masonry (flow)")
        rnd = vendor.onboarding_rounds.get()
    url = reverse("vendor_onboarding_review", args=[rnd.pk])
    assert response["Location"] == url
    assert not vendor.active
    # While the link is open, the next step is the vendor's: nobody waits on it.
    F.handed_to(world, as_, url, set(), step="invited")

    # 2. The vendor opens its link and submits the form; the board is told.
    send_open_link(rnd)
    effects.mark()
    fill_and_submit(rnd)
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED
    deciders = set(F.BOARD)  # the inviter too (D-SIMPLER)
    F.emailed(effects, sorted(F.BOARD), "Creek Masonry (flow)")
    assert vo.approvals_needed() >= 1
    words = effects.emailed("president")[0].body
    assert ("a board member needs" in words) is (vo.approvals_needed() == 1)
    F.handed_to(world, as_, url, deciders, step="the vendor submits")

    # 3. Board members approve until it is active.
    approved = set()
    for key in sorted(deciders):
        rnd.refresh_from_db()
        if rnd.status != RoundStatus.SUBMITTED:
            break
        effects.mark()
        assert (
            as_(key)
            .post(
                reverse("vendor_onboarding_action", args=[rnd.pk, "approve"]),
                {"seen": vo.approved_version(rnd)},
            )
            .status_code
            == 302
        )
        approved.add(key)
        rnd.refresh_from_db()
        if rnd.status == RoundStatus.SUBMITTED:
            F.handed_to(world, as_, url, deciders - approved, step=f"{key} approves")
    assert rnd.status == RoundStatus.APPROVED
    assert len(approved) == vo.approvals_needed()
    vendor.refresh_from_db()
    assert vendor.active
    F.handed_to(world, as_, url, set(), step="active")
    F.emailed(effects, [inviter], "now an active vendor")
    # 0.89.0: the vendor hears it too, at the address its link went to.
    assert [m for m in effects.emailed("masonry.flow@vendor.example") if "approved" in m.body]
    if manager:  # the inviter is not on the board: refused, nothing recorded
        effects.mark()
        assert as_("manager").post(
            reverse("vendor_onboarding_action", args=[rnd.pk, "approve"]),
            {"seen": vo.approved_version(rnd)},
        ).status_code in (302, 403, 404)
        assert effects.nothing_changed(), effects.changes()


# --- Owner notice: draft -> another board member approves -> email + paper -> mailed ---------


@pytest.mark.scenario("flow.owner_comms")
@MANAGER
def test_flow_an_owner_notice_from_draft_to_letters_mailed(
    world, as_, effects, background_worker, manager
):
    from comms import owner_comms
    from ledger import special_assessments

    F.setup(world, manager)
    drafter = F.first_staff(manager)
    sa = special_assessments.levy(
        title="Culvert repair (flow)",
        purpose="Replace the culvert under the entrance.",
        total_cents=4_400,
        due_dates=[timezone.localdate() + datetime.timedelta(days=30)],
        resolution_ref="R-2026-30 (flow)",
        vote_ref="Owners' vote 2026-12 (flow)",
        actor=world.user("president"),
    )

    # 1. Drafted by the manager (with none, the treasurer): waiting for a
    #    board member to send it, its writer too (D-ASK).
    comm = special_assessments.draft_notice(sa, actor=world.user(drafter))
    url = reverse("owner_communication", args=[comm.pk])
    assert owner_comms.status(comm).state == owner_comms.WAITING
    F.handed_to(world, as_, url, set(F.BOARD), step="drafted")

    # 2. Another board member sends it from its page: it goes out.
    approver = "secretary"
    effects.mark()
    with background_worker():
        response = as_(approver).post(reverse("owner_communication_approve", args=[comm.pk]))
    assert response.status_code == 302
    st = owner_comms.status(comm)
    assert st.state == owner_comms.SENT
    F.handed_to(world, as_, url, set(), step="approved")
    F.emailed(effects, ["sole_owner", "joint_a"], "Culvert repair (flow)")
    assert effects.letters_for("paper_owner") and effects.letters_for("paper_no_login")
    assert not effects.emailed("paper_owner") or all(
        "Culvert repair (flow)" not in m.body for m in effects.emailed("paper_owner")
    )
    assert not effects.emailed("tenant")

    # 3. The paper letters wait on whoever does paper mail (board and manager).
    mailing_url = reverse("paper_mail_detail", args=[st.release.mailing_id])
    F.handed_to(world, as_, mailing_url, F.staff(manager), step="letters queued")

    # 4. Printed and marked mailed: nothing left waiting.
    response = as_(drafter).post(
        reverse("paper_mail_mark", args=[st.release.mailing_id]),
        {"mailed_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    assert not owner_comms.status(comm).paper_waiting
    F.handed_to(world, as_, mailing_url, set(), step="marked mailed")


# --- Expense claim: claim -> board approval -> payment -> the claimant is told ----------------


@pytest.mark.scenario("flow.reimbursement", persona="committee_member")
@MANAGER
def test_flow_an_expense_claim_from_claim_to_paid(world, as_, effects, manager):
    from core.models import FeatureSetting
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb
    from operations.models import ExpenseCategory, ReimbursementClaim

    FeatureSetting.objects.update_or_create(key="reimbursements", defaults={"enabled": True})
    with _sys():
        category = ExpenseCategory.objects.create(code="5412", name="Supplies (flow)")
    F.setup(world, manager)
    payer = F.first_staff(manager)

    # 1. A committee member claims, with the receipt.
    response = as_("committee_member").post(
        reverse("reimbursement_new"),
        {
            "amount_cents": "18.00",
            "spent_on": (timezone.localdate() - datetime.timedelta(days=1)).isoformat(),
            "payee": "Garden center (flow)",
            "category": category.pk,
            "description": "Bulbs for the entrance",
            "receipts": pdf("receipt.pdf"),
        },
    )
    assert response.status_code == 302
    with _sys():
        claim = ReimbursementClaim.objects.get(payee="Garden center (flow)")
    url = reverse("reimbursement_detail", args=[claim.pk])
    assert "Garden center (flow)" in F.page(as_, "committee_member", url)
    F.handed_to(world, as_, url, set(F.BOARD), step="claimed")

    # 2. Board approval(s): the last one makes it payable; the claimant is told.
    approved = set()
    while rb.state(claim)["status"] == "awaiting":
        key = sorted(set(F.BOARD) - approved)[0]
        effects.mark()
        assert (
            as_(key).post(reverse("reimbursement_action", args=[claim.pk, "approve"])).status_code
            == 302
        )
        approved.add(key)
        if rb.state(claim)["status"] == "awaiting":
            F.handed_to(world, as_, url, set(F.BOARD) - approved, step=f"{key} approves")
    assert rb.state(claim)["status"] == "approved"
    F.emailed(effects, ["committee_member"], "approved")
    F.handed_to(world, as_, url, F.staff(manager), step="approved")

    # 3. Paid by transfer (the manager, or a board member with none): off every list.
    effects.mark()
    response = as_(payer).post(
        reverse("reimbursement_action", args=[claim.pk, "transfer"]),
        {"paid_on": timezone.localdate().isoformat(), "reference": "TRF-FLOW-1"},
    )
    assert response.status_code == 302
    assert rb.state(claim)["status"] == "paid"
    F.emailed(effects, ["committee_member"], "paid")
    F.handed_to(world, as_, url, set(), step="paid")
    claimant_page = F.page(as_, "committee_member", url)
    assert "Paid" in claimant_page and "Approved, to be paid" not in claimant_page


# --- Owner refund: propose -> another board member approves -> the check written ------------


@pytest.mark.scenario("flow.disbursement")
@MANAGER
def test_flow_a_refund_from_proposal_to_the_check_written(world, as_, effects, manager):
    from community.models import Account
    from ledger import disbursements
    from ledger.models import DisbursementCheck

    F.setup(world, manager)
    proposer = F.first_staff(manager)
    with _sys():
        account = Account.objects.get(lot=world.lots["credit_owner"], closed_on__isnull=True)

    # 1. The manager (with none, the treasurer) proposes refunding part of the credit.
    batch = disbursements.propose_refund(
        account=account, amount_cents=10_000, note="Owner asked (flow)", actor=world.user(proposer)
    )
    url = reverse("disbursement_detail", args=[batch.pk])
    F.handed_to(world, as_, url, set(F.BOARD) - {proposer}, step="proposed")

    # 2. Another board member approves on the page; the checks are to write.
    approved = set()
    while disbursements.batch_state(batch).status == "awaiting":
        key = sorted(set(F.BOARD) - {proposer} - approved)[0]
        response = as_(key).post(
            reverse("disbursement_action", args=[batch.pk, "approve"]), {"note": "Checked (flow)"}
        )
        assert response.status_code == 302
        approved.add(key)
        if disbursements.batch_state(batch).status == "awaiting":
            F.handed_to(
                world, as_, url, set(F.BOARD) - {proposer} - approved, step=f"{key} approves"
            )
    assert disbursements.batch_state(batch).status == "approved"
    F.handed_to(world, as_, url, F.staff(manager), step="approved: checks to write")

    # 3. The check is recorded as written: nothing left waiting.
    response = as_(proposer).post(
        reverse("disbursement_action", args=[batch.pk, "issue"]),
        {"first_number": "7101", "issued_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    with _sys():
        assert DisbursementCheck.objects.filter(number="7101", line__batch=batch).exists()
    F.handed_to(world, as_, url, set(), step="check written")
