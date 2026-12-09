"""End-to-end hand-offs for an architectural review and for an owner's account
change (owner 2026-12-08, 0.88.0: "I want to make sure the process flows
end-to-end not just each step in a unit test").

Each flow is walked through the pages, one actor at a time, with a manager
serving and with none (D188). After every step: the actor's page shows the new
state, whoever acts next has it waiting in My items and opens it, nobody else
has it (``flows.handed_to``)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import flows as F

pytestmark = pytest.mark.django_db

MANAGER = pytest.mark.parametrize("manager", [True, False], ids=["manager", "no_manager"])
CITE = "Decl. 9.3 (flow)"


def _sys():
    from core.scoping import system_access

    return system_access("flow: arc and accounts")


# --- Architectural review: file -> submit -> completeness -> neighbors -> votes -> decision ----


def _second_reviewer(world):
    """The committee chair joins the ARC (setup): two matching votes decide
    (arc.approvals_required, 2 by default), and the persona world has one."""
    from community import services as community
    from community.models import Role
    from core.policy import SYSTEM

    community.grant_role(
        person=world["committee_chair"].person,
        role=Role.ARC_REVIEWER,
        start_date=timezone.localdate() - datetime.timedelta(days=10),
        actor=SYSTEM,
    )


def _project_types():
    from arc.models import ArcProjectType

    with _sys():
        ArcProjectType.objects.update_or_create(name="Shed", defaults={"active": True})


@pytest.mark.scenario("flow.arc", persona="sole_owner")
@MANAGER
def test_flow_an_arc_application_from_filing_to_the_applicants_decision(
    world, as_, effects, manager
):
    from arc import notify
    from arc.models import ArcRequest, SignoffRequest

    F.setup(world, manager)
    _project_types()
    _second_reviewer(world)
    intake = F.first_staff(manager)
    reviewers = {"arc_reviewer", "committee_chair"}

    # 1. The owner files the application on the New request page: a draft,
    #    theirs alone; nobody is asked yet.
    response = as_("sole_owner").post(
        reverse("arc_list") + "?mine=1",
        {
            "lot": world["sole_owner"].lot.pk,
            "project_types": ["Shed"],
            "locations": ["rear"],
            "title": "Garden shed (flow)",
            "description": "An 8 by 10 foot cedar shed.",
            "planned_start": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 302
    with _sys():
        req = ArcRequest.objects.get(title="Garden shed (flow)")
    url = reverse("arc_detail", args=[req.pk])
    assert req.state == "draft"
    F.handed_to(world, as_, url, set(), step="filed as a draft")

    # 2. Submitted: the completeness check waits on the manager, or with no
    #    manager on every board member (D188), never on the committee first.
    effects.mark()
    assert as_("sole_owner").post(reverse("arc_action", args=[req.pk, "submit"])).status_code == 302
    req.refresh_from_db()
    assert req.state == "submitted"
    F.handed_to(world, as_, url, {"manager"} if manager else F.BOARD, step="submitted")
    assert "confirm the application has everything" in F.page(as_, intake, url)

    # 3. Received complete: the review clock runs and each ARC reviewer is
    #    asked for their vote.
    assert as_(intake).post(reverse("arc_action", args=[req.pk, "accept"])).status_code == 302
    req.refresh_from_db()
    assert req.state == "in_review"
    F.handed_to(world, as_, url, reviewers, step="received complete")

    # 4. Neighbors asked: the joint owners are emailed a link; the home on
    #    paper is asked on the printed form (marked asked, its date running).
    effects.mark()
    response = as_(intake).post(
        reverse("arc_affected", args=[req.pk]),
        {"lots": "; ".join(world.lots[n].label for n in ("joint", "paper_no_login"))},
    )
    assert response.status_code == 302
    with _sys():
        asked = {s.lot_id: s for s in SignoffRequest.objects.filter(arc_request=req)}
    joint, paper = asked[world.lots["joint"].pk], asked[world.lots["paper_no_login"].pk]
    assert joint.sent_at is not None and paper.sent_at is not None
    link = reverse("signoff_detail", args=[joint.pk])
    for owner in ("joint_a", "joint_b"):
        F.emailed(effects, [owner], link)
    form = as_(intake).get(reverse("arc_signoff_form", args=[req.pk]))
    assert form.status_code == 200 and form["Content-Type"] == "application/pdf"
    F.handed_to(world, as_, url, reviewers, step="neighbors asked")

    # 5. One reviewer votes: the other is still asked, the voter is not.
    vote = {"outcome": "approved", "citation": CITE}
    as_("arc_reviewer").post(reverse("arc_decide", args=[req.pk, "decision"]), vote)
    req.refresh_from_db()
    assert req.state == "in_review"
    F.handed_to(world, as_, url, {"committee_chair"}, step="first vote")

    # 6. The second matching vote decides: off everyone's list; the applicant
    #    is emailed (the worker's job) and reads the decision and the letter.
    as_("committee_chair").post(reverse("arc_decide", args=[req.pk, "decision"]), vote)
    req.refresh_from_db()
    assert req.state == "approved"
    F.handed_to(world, as_, url, set(), step="decided")
    (decision,) = req.decisions.all()
    effects.mark()
    assert notify.send_decision_email(decision.pk) == 1
    (message,) = effects.emailed("sole_owner")
    assert "approved" in message.subject.lower() and url in message.body
    assert "Approved" in F.page(as_, "sole_owner", url)
    letter = as_("sole_owner").get(reverse("arc_letter", args=[req.pk, decision.pk]))
    assert letter.status_code == 200 and letter["Content-Type"] == "application/pdf"
    # Another owner never reaches it.
    assert as_("credit_owner").get(url).status_code == 404


# --- Account change: an owner asks -> a board member decides -> the owner is told ----------


def _changes(lot):
    from community.models import AccountChangeRequest

    with _sys():
        return list(AccountChangeRequest.objects.filter(account__lot=lot).order_by("pk"))


def _board_waiting(world, lot) -> set[str]:
    """Who has the change waiting: its row opens the home's accounts."""
    return F.waiting_on(world, reverse("lot_detail", args=[lot.pk]))


@pytest.mark.scenario("flow.account_change", persona="sole_owner")
@MANAGER
def test_flow_an_added_contact_from_the_owners_ask_to_the_board_decision(
    world, as_, effects, manager
):
    from community.models import Account, AccountContact

    F.setup(world, manager)
    lot = world["sole_owner"].lot
    with _sys():
        account = Account.objects.get(lot=lot, closed_on__isnull=True)

    # 1. The owner asks on My home to add a household member.
    effects.mark()
    response = as_("sole_owner").post(
        reverse("account_change_request", args=[account.pk]),
        {
            "action": "add",
            "kind": "authorized",
            "name": "Riley Helper (flow)",
            "email": "riley.helper@persona.example.com",
        },
    )
    assert response.status_code == 302
    (change,) = _changes(lot)
    assert change.state == "pending"
    assert "Riley Helper (flow)" in F.page(as_, "sole_owner", reverse("my_lot"))
    # Board members only (account.approve_change), never the manager.
    assert _board_waiting(world, lot) == F.BOARD
    F.handed_to(world, as_, reverse("lot_detail", args=[lot.pk]), F.BOARD, step="asked")

    # 2. A board member approves on the home's page: the contact is on the
    #    account, the owner is emailed, nobody has it waiting.
    effects.mark()
    response = as_("secretary").post(reverse("account_change_decide", args=[change.pk, "approve"]))
    assert response.status_code == 302
    (change,) = _changes(lot)
    assert change.state == "approved" and change.decided_by_id == world.user("secretary").pk
    with _sys():
        assert (
            AccountContact.objects.active()
            .filter(account=account, person__display_name="Riley Helper (flow)")
            .exists()
        )
    F.emailed(effects, ["sole_owner"], "approved")
    assert _board_waiting(world, lot) == set()


@pytest.mark.scenario("flow.account_change", persona="joint_a")
@MANAGER
def test_flow_an_own_rename_through_the_ownership_prompt_to_a_transfer_and_a_declined_rename(
    world, as_, effects, manager
):
    """0.88.0: an owner asks only for their own name (My profile, D41
    addendum); a name that looks like another person's asks whether the home
    is being sold, and "Yes" opens the owners' transfer request on My home
    (b088-home-profile), which reaches the board with Start the transfer and
    no Approve."""
    from community.models import Person
    from ledger.accounts import current_account_id

    F.setup(world, manager)
    lot = world.lots["joint"]
    url = reverse("my_name_change")
    data = {"display_name": "Morgan Different (flow)", "legal_name": "", "reason": "New name"}

    # 1. A name that looks like a different person asks first; nothing is sent.
    effects.mark()
    page = as_("joint_a").post(url, data).content.decode()
    assert 'data-testid="ownership-prompt"' in page
    assert _changes(lot) == [] and not effects.audit("account.change_requested")

    # 2. "Yes, the home is being sold" opens the transfer request on My home
    #    for this home, the buyer filled in; still nothing sent.
    response = as_("joint_a").post(url, {**data, "different": "transfer"})
    assert response["Location"].startswith(reverse("my_lot"))
    my_home = F.page(as_, "joint_a", reverse("my_lot"))
    assert 'data-testid="transfer-prefilled"' in my_home
    assert _changes(lot) == []

    # 3. The owner sends the transfer request: the board has it, with Start
    #    the transfer and no Approve.
    with _sys():
        account_id = current_account_id(lot.pk)
    closing = (timezone.localdate() + datetime.timedelta(days=45)).isoformat()
    response = as_("joint_a").post(
        reverse("account_change_request", args=[account_id]),
        {
            "action": "transfer",
            "settlement_date": closing,
            "name": "Morgan Different (flow)",
            "reason": "Under agreement",
        },
    )
    assert response.status_code == 302
    (transfer,) = _changes(lot)
    assert transfer.action == "transfer" and transfer.state == "pending"
    detail = reverse("lot_detail", args=[lot.pk])
    F.handed_to(world, as_, detail, F.BOARD, step="transfer asked")
    card = F.page(as_, "president", detail)
    assert reverse("lot_transfer_sale", args=[lot.pk]) + f"?from_request={transfer.pk}" in card
    assert reverse("account_change_decide", args=[transfer.pk, "approve"]) not in card

    # 4. The sale falls through: declined with a note, the owner is emailed.
    effects.mark()
    response = as_("treasurer").post(
        reverse("account_change_decide", args=[transfer.pk, "decline"]),
        {"note": "The sale is off, as you said."},
    )
    assert response.status_code == 302
    F.emailed(effects, ["joint_a"], "The sale is off, as you said.")

    # 5. Back: "No, it's my name" sends the rename, flagged for the board.
    response = as_("joint_a").post(url, {**data, "different": "same"})
    assert response.status_code == 302
    change = _changes(lot)[-1]
    assert change.action == "rename_owner" and change.name_looks_different is True
    F.handed_to(world, as_, detail, F.BOARD, step="rename asked")
    assert 'data-testid="name-looks-different"' in F.page(as_, "president", detail)

    # 6. Declined with a note: the asker is emailed, the name stays, nobody
    #    has it waiting.
    effects.mark()
    response = as_("treasurer").post(
        reverse("account_change_decide", args=[change.pk, "decline"]),
        {"note": "Please send the recorded deed."},
    )
    assert response.status_code == 302
    assert _changes(lot)[-1].state == "declined"
    with _sys():  # read afresh; never refresh the world's shared Person
        name = Person.objects.get(pk=world["joint_a"].person.pk).display_name
    assert name != "Morgan Different (flow)"
    F.emailed(effects, ["joint_a"], "Please send the recorded deed.")
    F.handed_to(world, as_, detail, set(), step="declined")
