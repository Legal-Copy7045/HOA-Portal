"""Whoever must act sees it (owner 2026-12-08, 0.88.0).

"Someone requested a resale certificate, but it doesn't appear in the Board
members list of things to do ... It also doesn't appear for a manager." The
persona suite walked the resale request (the owner asks, the manager issues
the certificate) but asserted only the certificate's contents: nothing asked
whether the request reached anyone's My items. This file asks it of every
function by which someone creates a matter another person must act on:

* each case creates its matter the way its page does (the service the page
  wraps, as the persona who asks);
* for **every** persona with a login, the matter is in their My items (and
  counted on the My items page and badge total) exactly when they are one of
  those who must act: everyone holding the step's permission, less the people
  whose own matter it is (D65); never anyone else;
* each case runs with the manager serving and with no manager (owner
  2026-12-08: "If there's no manager, all Manager activities should default
  to all board members");
* ``test_every_owner_side_permission_is_routed_or_reasoned`` classifies every
  permission an owner, household member or committee member holds: a new way
  of asking for something fails it until it has a case here (or a reason why
  nothing waits on anyone). That is the check that would have caught the
  resale certificate: ``resale.request`` had no case.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

BOARD = set(P.BOARD)
BOARD_AND_MANAGER = BOARD | {"manager"}


@dataclass(frozen=True)
class Case:
    key: str
    function: str  # the persona-suite function (matrix.FUNCTIONS)
    make: Callable  # (world, settings) -> (url of the matter, words its My items title holds)
    with_manager: frozenset
    without_manager: frozenset


def _sys():
    from core.scoping import system_access

    return system_access("persona: who must act")


# --- How each matter is made (the service its page wraps) ------------------------------


def _resale(who):
    def make(world, settings):
        from ledger import services as ledger

        obj = ledger.request_resale(
            lot=world[who].lot, requester_name="Seller (persona)", actor=world.user(who)
        )
        return reverse("resale_detail", args=[obj.pk]), "Resale certificate"

    return make


def _records(who):
    def make(world, settings):
        from governance import services as gov

        obj = gov.submit_records_request(
            description="The 2025 reserve study (persona)", actor=world.user(who)
        )
        return reverse("records_request_detail", args=[obj.pk]), "Records request"

    return make


def _owner_request(world, settings):
    from operations import services as ops

    obj = ops.submit_request(
        lot=world["sole_owner"].lot,
        request_type="general",
        subject="Streetlight out (persona)",
        description="The light by the mailbox is out.",
        actor=world.user("sole_owner"),
    )
    return reverse("request_detail", args=[obj.pk]), "Streetlight out"


def _arc(world, settings):
    from arc import services as arc

    req = arc.create_request(
        lot=world["sole_owner"].lot,
        title="Garden shed (persona)",
        description="An 8 by 10 foot shed.",
        actor=world.user("sole_owner"),
    )
    arc.ARC.apply(req, "submit", actor=world.user("sole_owner"))
    return reverse("arc_detail", args=[req.pk]), "Garden shed"


def _account_change(world, settings):
    from community import services as community
    from community.models import Account

    with _sys():
        account = Account.objects.get(lot=world["sole_owner"].lot, closed_on__isnull=True)
    community.request_account_change(
        account,
        action="add",
        kind="authorized",
        name="Pat Helper (persona)",
        email="pat.helper@persona.example.com",
        actor=world.user("sole_owner"),
    )
    return reverse("lot_detail", args=[world["sole_owner"].lot.pk]), "on the account"


def _reservation(world, settings):
    from community import reservations
    from community import services as community
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="reservations", defaults={"enabled": True})

    area = community.save_common_area(
        name="Pavilion (persona)", kind="amenity", actor=world.user("president")
    )
    reservations.save_area_settings(
        area, bookable=True, needs_approval=True, allow_tenants=True, actor=world.user("president")
    )
    starts = (timezone.now() + datetime.timedelta(days=6)).replace(
        hour=15, minute=0, second=0, microsecond=0
    )
    obj = reservations.request_reservation(
        area=area,
        lot_id=world["sole_owner"].lot.pk,
        starts_at=starts,
        ends_at=starts + datetime.timedelta(hours=2),
        purpose="Birthday (persona)",
        actor=world.user("sole_owner"),
    )
    return reverse("reservation_detail", args=[obj.pk]), "Pavilion"


def _topic(world, settings):
    from governance import agenda

    req = agenda.request_topic(
        lot=world["sole_owner"].lot,
        title="Speed bumps on Persona Lane",
        actor=world.user("sole_owner"),
    )
    return reverse("agenda_item", args=[req.agenda_item_id]), "Speed bumps"


def _setup_link(world, settings):
    from allauth.account.models import EmailAddress

    from accounts.setup_requests import record_request

    # Confirmed when they activated, as every sign-up does.
    user = world.user("unenrolled")
    EmailAddress.objects.update_or_create(user=user, email=user.email, defaults={"verified": True})
    # An owner gets the link by email, three times a day; after that the board is asked
    # (D59 as amended 2026-12-25).
    asked = [record_request(world.user("unenrolled").pk) for _ in range(4)]
    assert asked == ["sent", "sent", "sent", "recorded"]
    return (
        reverse("person_detail", args=[world["unenrolled"].person.pk]),
        "asked for a new setup link",
    )


def _vendor_onboarding(world, settings):
    from operations import vendor_onboarding as vo
    from operations.tests.vendor_helpers import enable, fill_and_submit

    enable(settings)  # the test-only vendor document key

    vendor = vo.invite_vendor(
        name="Gutter Guys (fictional)",
        email="gutters@vendor.example",
        services="Gutter cleaning",
        vendor_type="contractor",
        actor=world.user("president"),
    )
    with _sys():
        rnd = vendor.onboarding_rounds.get()
    fill_and_submit(rnd)
    return reverse("vendor_onboarding_review", args=[rnd.pk]), "Gutter Guys"


def _reimbursement(world, settings):
    from core.models import FeatureSetting
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb
    from operations.models import ExpenseCategory

    FeatureSetting.objects.update_or_create(key="reimbursements", defaults={"enabled": True})
    with _sys():
        category = ExpenseCategory.objects.create(code="5411", name="Supplies (who acts)")
    claim = rb.submit(
        amount_cents=1800,
        spent_on=timezone.localdate() - datetime.timedelta(days=2),
        payee="Hardware store (who acts)",
        category=category,
        description="Paint for the mailbox posts",
        files=[pdf("receipt.pdf")],
        actor=world.user("committee_chair"),
    )
    return reverse("reimbursement_detail", args=[claim.pk]), ""


CASES = (
    Case(
        "resale_by_an_owner",
        "resale.request",
        _resale("sole_owner"),
        frozenset(BOARD_AND_MANAGER),
        frozenset(BOARD),
    ),
    Case(
        "resale_on_a_board_members_own_home",
        "resale.request",
        _resale("president"),
        frozenset(BOARD_AND_MANAGER - {"president"}),
        frozenset(BOARD - {"president"}),
    ),
    Case(
        "records_request_by_an_owner",
        "records_request.submit",
        _records("sole_owner"),
        frozenset(BOARD_AND_MANAGER),
        frozenset(BOARD),
    ),
    Case(
        "records_request_by_a_board_member",
        "records_request.submit",
        _records("treasurer"),
        frozenset(BOARD_AND_MANAGER - {"treasurer"}),
        frozenset(BOARD - {"treasurer"}),
    ),
    Case(
        "owner_question",
        "request.submit",
        _owner_request,
        frozenset(BOARD_AND_MANAGER),
        frozenset(BOARD),
    ),
    # The completeness check is one role's to-do (WD-BOARD-029): the manager
    # when one serves, else the board (0.88.0; it was the committee).
    Case(
        "arc_application",
        "arc.submit",
        _arc,
        frozenset({"manager"}),
        frozenset(BOARD),
    ),
    # Changes to an account are the board's to approve (never the manager's).
    Case(
        "account_change",
        "account.request_change",
        _account_change,
        frozenset(BOARD),
        frozenset(BOARD),
    ),
    Case(
        "common_area_booking",
        "reservation.request",
        _reservation,
        frozenset(BOARD_AND_MANAGER),
        frozenset(BOARD),
    ),
    # Accepting an owner's topic is the board's (agenda.decide).
    Case(
        "meeting_topic",
        "agenda.request_topic",
        _topic,
        frozenset(BOARD),
        frozenset(BOARD),
    ),
    Case(
        "setup_link_asked_for",
        "signin.setup_link_request",
        _setup_link,
        frozenset(BOARD),
        frozenset(BOARD),
    ),
    # Board members approve a vendor; the one who sent the link is not asked.
    Case(
        "vendor_onboarding_form",
        "vendors.onboarding_submit",
        _vendor_onboarding,
        frozenset(BOARD - {"president"}),
        frozenset(BOARD - {"president"}),
    ),
    Case(
        "expense_claim",
        "reimbursement.claim",
        _reimbursement,
        frozenset(BOARD),
        frozenset(BOARD),
    ),
)

# Who makes each kind of matter (for the guard below): every owner-side
# permission is either one of these, or in NOTHING_WAITS with the reason.
ROUTED_PERMISSIONS = {
    "resale.request": "resale_by_an_owner",
    "records_request.submit": "records_request_by_an_owner",
    "request.submit": "owner_question",
    "arc.submit": "arc_application",
    "account.request_change": "account_change",
    "reservation.request": "common_area_booking",
    "agenda.request_topic": "meeting_topic",
    "reimbursement.submit": "expense_claim",
}
NOTHING_WAITS = {
    "coowner.invite": "an owner's email invitation goes straight to the co-owner, who acts on "
    "it; the board is told of the sign-up, nothing waits for it (D-OWNER-SETUP)",
    "owner_setup.use": "one's own setup steps; nothing waits for anyone (D-OWNER-SETUP)",
    "volunteer.take_part": "taking a turn, offering a swap or signing the volunteer terms: a swap "
    "offer is emailed to the neighbors it names and answered on Volunteering; a turn nobody "
    "takes is emailed to the committee by operations.volunteering.send_reminders (D-VOLUNTEER); "
    "a request for help is emailed to its list and waits on their Volunteer page "
    "(D-VOLUNTEER-KINDS)",
    "volunteer.run": "the committee's or board's own work on its activity; nothing waits for "
    "anyone else, and turns nobody covers are emailed to the board (D-VOLUNTEER)",
    "inspection.record": "a facilities committee member's inspection: problems found wait "
    "for the board on Inspections & upkeep and My items, urgent ones by email (D-INSPECT)",
    "inspection.status": "reads the common areas' upkeep status on Our community (D-INSPECT)",
    "assistant.ask": "asking the help assistant answers at once; nothing waits for anyone "
    "(D-ASSISTANT)",
    "committee.mine": "reads one's own committees",
    "committee.reply": "a reply on a committee thread: the thread's own unread marks",
    "committee.sender_propose": (
        "a committee sender proposal: core.my_items._committee_sender_items, "
        "governance/tests/test_social_committee.py"
    ),
    "esign.sign": "signs a document someone sent: the sender's own list",
    "esign.verify": "checks a signature; nothing is created",
    "event.bring": "a sign-up line on an event; the committee reads the sheet",
    "event.bring_for_others": "a sign-up line on an event; the committee reads the sheet",
    "event.rsvp": "an RSVP; counted, nobody approves it",
    "help.checklist": "one's own Getting started list",
    "guide.owners": "reading the illustrated guide in Help (D-GUIDES); nothing is made",
    "guide.arc": "reading the ARC reviewers' illustrated guide (D-GUIDES); nothing is made",
    "meeting.arrive": "an owner's \"I'm here\" at a meeting's check-in: counted on the "
    "chair's screen during the meeting; nobody approves it",
    "meetings.archive": "reads past meetings",
    "payment_plan.acknowledge": "the owner's own step on a plan the board made",
    "payments.pay": "a payment; failures and reviews reach the board through Stripe's own items",
    "reimbursement.menu": "reads one's own claims",
    "sms.opt_in": "one's own text-message choice",
    "sms.payment_texts": "one's own text-message choice",
    "social.announce": "a committee announcement; sent by the committee itself",
    "social.event_manage": "the committee's own events",
    "social.rsvp_names": "reads the RSVP list",
    "survey.committee_manage": "the committee's own surveys",
    "survey.respond": "an answer; counted, nobody approves it",
    "vendor_review.report": (
        "a report of a review: Review moderation (community/tests/test_vendor_reviews.py::"
        "test_moderation_items_in_my_items_and_decisions_waiting)"
    ),
    "vendor_review.write": (
        "a review waiting for moderation: Review moderation (community/tests/"
        "test_vendor_reviews.py::test_moderation_items_in_my_items_and_decisions_waiting)"
    ),
    "vote.cast": "a ballot; counted, nobody approves it",
}


def _end_the_manager(world):
    from community import services as community
    from community.models import Role, RoleAssignment
    from core.manager_routing import manager_serving
    from core.policy import SYSTEM

    with _sys():
        rows = list(
            RoleAssignment.objects.active().filter(
                role=Role.MANAGER, person=world["manager"].person
            )
        )
    for row in rows:
        community.end_role(
            row, end_date=timezone.localdate() - datetime.timedelta(days=1), actor=SYSTEM
        )
    from core import policy

    policy.invalidate_roles()
    for persona in world.personas.values():
        if persona.user is not None:
            persona.user.__dict__.pop("_roles_cache", None)
    assert not manager_serving()


def _logins(world):
    return [k for k in P.KEYS if world[k].user is not None]


def _matching(items, url, words):
    """Work for the association (the board side): a claimant's or asker's
    own tracking row on their home side is theirs, not someone's to act on."""
    from core.my_items import BOARD_SIDE

    return [
        i
        for i in items
        if i.side == BOARD_SIDE
        and i.url.split("#")[0].split("?")[0] == url
        and (not words or words in i.title)
    ]


def _check(world, as_, settings, case: Case, expected: frozenset):
    from core.my_items import items_for, nav_counts

    keys = _logins(world)
    before = {k: nav_counts(world.user(k))["my_items"] for k in keys}
    url, words = case.make(world, settings)
    from core import policy

    policy.invalidate_roles()
    wrong = []
    for k in keys:
        items = items_for(world.user(k))
        found = _matching(items, url, words)
        if bool(found) != (k in expected):
            wrong.append(f"{k}: {'has' if found else 'lacks'} it")
            continue
        if k in expected:
            after = nav_counts(world.user(k))["my_items"]
            # Listed once, and the badge total counts it (other steps of the
            # same matter, such as a reviewer's vote, may count as well).
            assert len(found) == 1 and after >= before[k] + 1, (case.key, k, before[k], after)
    assert not wrong, f"{case.key}: " + "; ".join(wrong)
    # The My items page itself lists it for one who must act (both sides).
    first = sorted(expected)[0]
    page = as_(first).get(reverse("my_items") + "?side=all").content.decode()
    assert f'href="{url}' in page, (case.key, first)


@pytest.mark.scenario("routing.who_must_act")
@pytest.mark.parametrize("case", CASES, ids=[c.key for c in CASES])
def test_a_new_matter_reaches_whoever_must_act_and_nobody_else(world, as_, effects, settings, case):
    _check(world, as_, settings, case, case.with_manager)


@pytest.mark.scenario("routing.who_must_act")
@pytest.mark.parametrize("case", CASES, ids=[c.key for c in CASES])
def test_with_no_manager_the_managers_work_reaches_every_board_member(
    world, as_, effects, settings, case
):
    _end_the_manager(world)
    _check(world, as_, settings, case, case.without_manager)


@pytest.mark.scenario("routing.who_must_act")
@pytest.mark.quality_exempt("a classification guard over core.policy, no matter is made")
def test_every_owner_side_permission_is_routed_or_reasoned():
    from core import policy

    side = {
        policy.OWNER,
        policy.AUTHORIZED,
        policy.TENANT,
        policy.VIEW_ONLY,
        policy.FORMER_OWNER,
        policy.COMMITTEE_MEMBER,
    }
    keys = {c.key for c in CASES}
    missing = []
    for action, groups in sorted(policy.PERMISSIONS.items()):
        if not groups & side or "view" in action.split(".")[-1]:
            continue
        if action in ROUTED_PERMISSIONS:
            assert ROUTED_PERMISSIONS[action] in keys, action
        elif action not in NOTHING_WAITS:
            missing.append(action)
    assert not missing, (
        "These owner-side actions are neither checked to reach whoever must act "
        f"(CASES) nor reasoned in NOTHING_WAITS: {missing}"
    )
    assert not set(ROUTED_PERMISSIONS) & set(NOTHING_WAITS)
