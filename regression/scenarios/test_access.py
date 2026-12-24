"""Who may do what, for every persona (docs/claude/authorization.md).

The expectations are written from the documented rules, not read from
``core.policy.PERMISSIONS``: the manager never decides, the sysadmin sees no
owner data, a former owner is read-only, a tenant has no balance or votes, a
view-only contact cannot act, committee members get no board power, every
board member holds every board action (D158, D170 default), and so on. The
page half walks the same rules through the pages each persona opens.
"""

import pytest
from django.urls import reverse

from core import policy
from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

ACTIONS = sorted(policy.PERMISSIONS)
BOARD_ONLY = sorted(a for a, groups in policy.PERMISSIONS.items() if groups == {policy.BOARD})

# Decisions the manager never takes (authorization.md: "never approves
# invoices, decides ARC or violations, changes rules, or votes"; D146, D66).
MANAGER_NEVER = [
    "invoice.approve",
    "arc.decide",
    "arc.appeal_decide",
    "violation.decide",
    "vote.cast",
    "community.manage_rules",
    "ledger.reverse_charge",
    "disbursement.approve",
    "payment_plan.approve",
    "writeoff.approve",
    "reimbursement.approve",
    "capital_project.approve",
    "insurance.decide",
    "investments.approve",
    "budget.adopt",
    "special_assessment.levy",
    "account.approve_change",
    "books.journal_approve",
    "chargeback.approve",
    "interfund.approve",
    "vendor.onboarding_approve",
    "minutes.adopt",
    "login.suspend",
    "person.manage",
    "seat.manage",
    "role.sysadmin.approve",
    "mfa_reset.approve",
    "anomaly.decide",
    "capital_contribution.decide",
]
# Owner data the sysadmin never reaches by virtue of the role.
OWNER_DATA = [
    "lot.view_own",
    "lot.view_all",
    "directory.view",
    "ledger.view_own",
    "finance.view",
    "arc.view_all",
    "violation.view_all",
    "roster.view",
    "person.manage",
    "account.manage",
    "request.manage",
    "books.view",
    "statements.view",
    "inbox.view",
    "vote.cast",
]
# Things a person does: never by a former owner, a view-only contact or an auditor.
ACTING_WORDS = (
    "manage",
    "approve",
    "decide",
    "submit",
    "cast",
    "pay",
    "request",
    "propose",
    "record",
    "post",
    "issue",
    "levy",
    "adopt",
    "send",
    "publish",
    "write",
    "rsvp",
    "respond",
    "enter",
    "sign",
)
OWNER_CAN = [
    "lot.view_own",
    "ledger.view_own",
    "vote.cast",
    "payments.pay",
    "request.submit",
    "arc.submit",
    "event.rsvp",
    "announcement.view",
]
NON_BOARD = [k for k in P.LOGINS if k not in P.BOARD and k != "unenrolled"]


def _allowed(user) -> set[str]:
    return {a for a in ACTIONS if policy.can(user, a)}


def _acting(action: str) -> bool:
    tail = action.split(".")[-1]
    return any(w in tail for w in ACTING_WORDS)


@pytest.mark.scenario("access.permission_rules")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_the_persona_groups_match_the_roles_the_portal_computes(world, who):
    """personas.GROUPS (used by mutate.py) is what core.policy computes."""
    assert set(policy.roles_for(world.user(who)).groups) == set(P.GROUPS[who]), who


@pytest.mark.scenario("access.permission_rules", persona="manager")
def test_the_manager_never_decides(world):
    held = sorted(a for a in MANAGER_NEVER if policy.can(world.user("manager"), a))
    assert held == []


@pytest.mark.scenario("access.permission_rules", persona="sysadmin")
def test_the_sysadmin_has_no_owner_data(world):
    user = world.user("sysadmin")
    assert sorted(a for a in OWNER_DATA if policy.can(user, a)) == []
    assert policy.can(user, "system.view_status")


@pytest.mark.scenario("access.permission_rules", persona="former_owner")
def test_a_former_owner_is_read_only(world):
    allowed = _allowed(world.user("former_owner"))
    assert "history.view_own" in allowed
    assert sorted(a for a in allowed if _acting(a)) == []
    for action in ("lot.view_own", "announcement.view", "calendar.view", "vote.cast"):
        assert action not in allowed, action


@pytest.mark.scenario("access.permission_rules", persona="tenant")
def test_a_tenant_has_community_pages_and_requests_but_no_balance_or_vote(world):
    allowed = _allowed(world.user("tenant"))
    for action in ("announcement.view", "calendar.view", "request.submit", "event.rsvp"):
        assert action in allowed, action
    for action in ("ledger.view_own", "vote.cast", "payments.pay", "account.request_change"):
        assert action not in allowed, action


@pytest.mark.scenario("access.permission_rules", persona="view_only")
def test_a_view_only_contact_sees_and_cannot_act(world):
    allowed = _allowed(world.user("view_only"))
    assert "lot.view_own" in allowed
    acting = sorted(a for a in allowed if _acting(a) and not a.startswith("help."))
    assert acting == [], acting


@pytest.mark.scenario("access.permission_rules", persona="auditor")
def test_the_auditor_reads_and_never_acts(world):
    allowed = _allowed(world.user("auditor"))
    assert "finance.view" in allowed and "books.view" in allowed
    acting = sorted(a for a in allowed if _acting(a) and not a.startswith("help."))
    assert acting == [], acting


@pytest.mark.scenario("access.permission_rules")
@pytest.mark.parametrize("who", [k for k in P.OWNER_LOGINS if k not in P.BOARD])
def test_every_owner_holds_the_owner_actions_and_no_board_action(world, who):
    allowed = _allowed(world.user(who))
    assert [a for a in OWNER_CAN if a not in allowed] == []
    assert sorted(set(BOARD_ONLY) & allowed) == []


@pytest.mark.scenario("access.permission_rules")
@pytest.mark.parametrize("who", P.BOARD)
def test_every_board_member_holds_every_board_action(world, who):
    """D158/D170: offices grant nothing extra. The one row that starts narrowed is the
    tolerances of the automations: President and Treasurer (owner 2026-12-24)."""
    user = world.user(who)
    narrowed = [] if who in ("president", "treasurer") else ["automation.set_tolerances"]
    assert [a for a in BOARD_ONLY if not policy.can(user, a)] == narrowed


@pytest.mark.scenario("access.permission_rules")
@pytest.mark.parametrize("who", NON_BOARD)
def test_nobody_off_the_board_holds_a_board_only_action(world, who):
    assert sorted(set(BOARD_ONLY) & _allowed(world.user(who))) == []


@pytest.mark.scenario("access.permission_rules")
@pytest.mark.parametrize(
    "who", ["committee_chair", "committee_member", "other_committee", "arc_reviewer"]
)
def test_committee_roles_add_only_their_committee_powers_to_an_owners(world, who):
    """D114: a committee membership is a homeowner-side role; the ARC role adds ARC review."""
    extra = _allowed(world.user(who)) - _allowed(world.user("sole_owner"))
    # A committee member signs the committee's documents (esign.sign); the ARC
    # reviewer works ARC mail in the association inbox (inbox_auth_071).
    allowed_prefixes = (
        "committee.",
        "social.",
        "survey.committee",
        "event.",
        "reimbursement.",
        "thread.",
        "esign.sign",
        # D-VOLUNTEER: a committee runs its own volunteer activities and sees their
        # board side (operations.volunteering.runs narrows it to its own committee).
        "volunteer.run",
        "volunteer.view_all",
        # D-INSPECT: a facilities committee member records that committee's
        # inspection plans only (operations.inspections.may_record checks the
        # committee); the permission alone opens no plan.
        "inspection.record",
        "inspection.view",
    )
    if who == "arc_reviewer":
        # Staff see the pre-launch message hold banner (D173, 0.83.0).
        # D-GUIDES: the ARC reviewers' own guide in Help (reading only).
        allowed_prefixes += (
            "arc.",
            "document.",
            "violation.view",
            "inbox.",
            "mail_hold.view",
            "guide.arc",
        )
    assert sorted(a for a in extra if not a.startswith(allowed_prefixes)) == []


@pytest.mark.scenario("access.permission_rules", persona="unenrolled")
def test_a_login_without_a_home_or_role_holds_nothing_that_acts(world):
    allowed = _allowed(world.user("unenrolled"))
    assert sorted(a for a in allowed if _acting(a)) == []


# --- Pages ---------------------------------------------------------------------------------

REFUSED = (403, 404)


def _status(client, url):
    return client.get(url).status_code


@pytest.mark.scenario("access.home_pages")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_another_homes_page_is_404_unless_the_board_or_staff_reads_every_home(
    world, as_, effects, who
):
    """Owner A never reaches owner B's home (cross-owner rule); the board,
    manager and auditor read every home (lot.view_all)."""
    target = world.lots["mixed"]  # nobody in PERSONAS but the mixed pair is on it
    response = as_(who).get(reverse("lot_detail", args=[target.pk]))
    text = response.content.decode()
    if who in (*P.BOARD, "manager", "auditor"):
        assert response.status_code == 200, f"{who}: {response.status_code}"
        assert target.street_address in text
        assert world["mixed_sole"].person.display_name in text
    elif who in ("mixed_sole", "mixed_joint"):
        assert response.status_code in (200, 302, *REFUSED)
        assert world["sole_owner"].person.display_name not in text
    else:
        assert response.status_code in REFUSED, f"{who} opened another home's page"
        assert target.street_address not in text
        assert world["mixed_sole"].person.display_name not in text
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("access.home_pages")
@pytest.mark.parametrize(
    "who", [*P.OWNER_LOGINS, "authorized", "view_only", "tenant", "former_owner", "sysadmin"]
)
def test_my_account_shows_only_the_personas_own_homes(world, as_, effects, who):
    response = as_(who).get(reverse("my_account"))
    text = response.content.decode()
    if who in ("tenant", "former_owner", "sysadmin"):
        assert response.status_code in (*REFUSED, 302), f"{who}: {response.status_code}"
        for lot in world.lots.values():
            assert lot.street_address not in text, f"{who} sees an account"
        assert effects.nothing_changed(), effects.changes()
        return
    assert response.status_code == 200, f"{who}: {response.status_code}"
    mine = {lot.pk for lot in world[who].lots}
    for name, lot in world.lots.items():
        if lot.pk in mine:
            assert lot.street_address in text, f"{who} does not see {name}"
        else:
            assert lot.street_address not in text, f"{who} sees {name}'s account"


@pytest.mark.scenario("access.home_pages", persona="former_owner")
def test_the_former_owner_sees_their_own_history_and_not_the_buyers(world, as_):
    response = as_("former_owner").get(reverse("my_history"))
    assert response.status_code == 200
    assert world.lots["sold"].street_address in response.content.decode()
    assert world["buyer"].person.display_name not in response.content.decode()


@pytest.mark.scenario("access.board_pages")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_the_homes_list_is_for_the_board_and_staff_only(world, as_, effects, who):
    response = as_(who).get(reverse("lot_list"))
    text = response.content.decode()
    if who in (*P.BOARD, "manager", "auditor"):
        assert response.status_code == 200, f"{who}: {response.status_code}"
        assert (
            world.lots["mixed"].street_address in text and world.lots["sold"].street_address in text
        )
    else:
        assert response.status_code in REFUSED, f"{who} opened the homes list"
        assert world.lots["mixed"].street_address not in text
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("access.board_pages")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_system_status_is_for_the_sysadmin_only(world, as_, effects, who):
    response = as_(who).get(reverse("system_status"))
    if who == "sysadmin":
        # D-SYSADMIN: the old address opens System administration.
        assert response.status_code == 302 and response["Location"] == reverse("sysadmin_home")
        response = as_(who).get(reverse("sysadmin_home"))
        assert response.status_code == 200
        assert "<h1>System administration</h1>" in response.content.decode()
    else:
        assert response.status_code in REFUSED, f"{who} opened System status"
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("sysadmin.no_owner_data", persona="sysadmin")
@pytest.mark.parametrize(
    "name",
    ["lot_list", "people", "my_account", "finance_overview", "ledger_home"],
)
def test_the_sysadmin_opens_no_owner_data_page(world, as_, effects, name):
    response = as_("sysadmin").get(reverse(name))
    assert response.status_code in REFUSED, name
    text = response.content.decode()
    for key in ("sole_owner", "arrears_owner", "joint_a"):
        assert world[key].person.display_name not in text, (name, key)
    assert world.lots["sole_owner"].street_address not in text
    assert effects.nothing_changed(), effects.changes()
