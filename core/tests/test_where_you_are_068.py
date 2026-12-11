"""0.68.0: knowing where you are in a process (walkthrough findings
WD-BOARD-011/016/028/029/030/033/038, WD-HOME-004/020/021, WP-HOME-020/021,
WP-BOARD-026). Presentation only: who may act is unchanged (core.policy), so
each test also checks the permission still holds for the roles that lost a
to-do or a line."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from arc import services as arc
from arc.models import ArcState
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import policy
from core.my_items import items_for
from core.policy import SYSTEM
from core.workflow import SKIPPED, strip

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    community.set_rule(key="arc.review_days", value="45", citation="Declaration §9.3", actor=SYSTEM)
    return {
        "lot": lot,
        "owner": make_member(lots=[lot]),
        "board": make_member(board=True),
        "reviewer": make_member(roles=[Role.ARC_REVIEWER]),
        "manager": make_member(roles=[Role.MANAGER]),
        "stranger": make_member(lots=[LotFactory()]),
    }


def _submitted(w, title="Rear fence"):
    req = arc.create_request(lot=w["lot"], title=title, description="4 ft", actor=w["owner"])
    return arc.ARC.apply(req, "submit", actor=w["owner"])


def _intake_items(user):
    return [i for i in items_for(user) if i.area == "Architectural review" and "#" in i.title]


# --- WD-BOARD-029 / WD-BOARD-011: one role checks completeness, in plain words -----------


def test_completeness_check_names_the_manager_and_is_only_the_managers_todo(w):
    req = _submitted(w)
    assert arc.intake_role() == policy.MANAGER
    words = "confirm the application has everything"
    assert strip(req, w["board"]).next_who == f"The manager: {words}"
    assert strip(req, w["reviewer"]).next_who == f"The manager: {words}"
    assert strip(req, w["owner"]).next_who == f"The manager: {words}"
    assert strip(req, w["manager"]).next_who == f"You: {words}"
    todo = _intake_items(w["manager"])
    assert [i.detail for i in todo] == [
        "Confirm the application has everything; this starts the 45-day review period "
        "(Declaration §9.3)"
    ]
    assert _intake_items(w["reviewer"]) == [] and _intake_items(w["board"]) == []
    # Presentation only: the committee and the board may still take the step.
    for user in (w["reviewer"], w["board"]):
        assert policy.can(user, "arc.intake")
        assert "accept" in {t.action for t in arc.ARC.available(req, user)}
    assert _intake_items(w["stranger"]) == [] and _intake_items(w["owner"]) == []


def test_without_a_manager_the_board_checks_completeness(w):
    # 0.88.0 (owner 2026-12-08, D188): the manager's work goes to the board
    # when no manager serves (it was the committee).
    from community.models import RoleAssignment
    from core.scoping import system_access

    with system_access("test"):
        RoleAssignment.objects.filter(role=Role.MANAGER).update(
            end_date=timezone.localdate() - datetime.timedelta(days=1)
        )
    req = _submitted(w)
    assert arc.intake_role() == policy.BOARD
    assert strip(req, w["board"]).next_who.startswith("You: ")
    assert strip(req, w["reviewer"]).next_who.startswith("The board: ")
    assert len(_intake_items(w["board"])) == 1
    assert _intake_items(w["reviewer"]) == []


def test_a_recused_manager_passes_the_completeness_check_to_the_board():
    # integ 0.68.0: the manager is a party to this home (D65), so the step
    # is another role's on this request, and still the manager's elsewhere;
    # 0.88.0 (D188): the board's (it was the committee's).
    lot = LotFactory()
    community.set_rule(key="arc.review_days", value="45", citation="Declaration §9.3", actor=SYSTEM)
    owner = make_member(lots=[lot])
    manager = make_member(roles=[Role.MANAGER], lots=[lot])
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    board = make_member(board=True)
    own = arc.ARC.apply(
        arc.create_request(lot=lot, title="Shed", description="x", actor=owner),
        "submit",
        actor=owner,
    )
    other_lot = LotFactory()
    other_owner = make_member(lots=[other_lot])
    other = arc.ARC.apply(
        arc.create_request(lot=other_lot, title="Deck", description="x", actor=other_owner),
        "submit",
        actor=other_owner,
    )
    assert arc.intake_role(own) == policy.BOARD
    assert arc.intake_role(other) == policy.MANAGER
    assert strip(own, reviewer).next_who.startswith("The board: ")
    assert not strip(own, manager).next_who.startswith("You")
    assert arc.waiting_on(own) == "The board"
    titles = [i.title for i in _intake_items(manager)]
    assert titles == [f"Request #{other.pk} · Deck"]
    assert [i.title for i in _intake_items(board)] == [f"Request #{own.pk} · Shed"]
    assert _intake_items(reviewer) == []


def test_with_the_whole_board_recused_the_committee_checks_completeness():
    lot = LotFactory()
    owner = make_member(board=True, lots=[lot])
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    req = arc.ARC.apply(
        arc.create_request(lot=lot, title="Fence", description="x", actor=owner),
        "submit",
        actor=owner,
    )
    assert arc.intake_role(req) == policy.ARC_REVIEWER
    assert [i.title for i in _intake_items(reviewer)] == [f"Request #{req.pk} · Fence"]


def test_review_period_wording_uses_the_configured_period(w):
    assert arc.review_period_words() == "the 45-day review period (Declaration §9.3)"
    community.set_rule(key="arc.review_days", value="30", citation="Bylaws §4", actor=SYSTEM)
    assert "the 30-day review period (Bylaws §4)" in arc.intake_task()


# --- WD-BOARD-028: the review queue shows what needs action and who it waits on ---------


def test_review_queue_defaults_to_needs_action_with_waiting_on(client, w):
    waiting = _submitted(w, "Zebra shed")
    arc.create_request(lot=w["lot"], title="Draft deck", description="x", actor=w["owner"])
    done = _submitted(w, "Old patio")
    arc.ARC.apply(done, "withdraw", actor=w["owner"])
    client.force_login(w["board"])
    html = client.get(reverse("arc_list")).content.decode()
    assert "Zebra shed" in html and "Draft deck" not in html and "Old patio" not in html
    assert 'data-testid="arc-waiting-on">The manager<' in html
    assert ">Needs action</a>" in html
    closed = client.get(reverse("arc_list") + "?show=closed").content.decode()
    assert "Old patio" in closed and "Zebra shed" not in closed
    every = client.get(reverse("arc_list") + "?show=all").content.decode()
    assert all(t in every for t in ("Zebra shed", "Draft deck", "Old patio"))
    # The owner's own list has no queue filter and no staff column.
    client.force_login(w["owner"])
    mine = client.get(reverse("arc_list")).content.decode()
    assert "arc-waiting-on" not in mine and "Draft deck" in mine
    # A stranger never sees another home's request.
    client.force_login(w["stranger"])
    assert "Zebra shed" not in client.get(reverse("arc_list")).content.decode()
    assert client.get(reverse("arc_detail", args=[waiting.pk])).status_code == 404


def test_waiting_on_words(w):
    req = _submitted(w)
    assert arc.waiting_on(req) == "The manager"
    for state, words in (
        (ArcState.IN_REVIEW, "The committee"),
        (ArcState.CHANGES_REQUESTED, "The owner"),
        (ArcState.APPROVED_PENDING_PERMIT, "The owner (township permit)"),
        (ArcState.APPEAL, "The board"),
        (ArcState.COMPLETED, ""),
    ):
        req.state = state
        assert arc.waiting_on(req) == words
    req.state, req.referred_stage = ArcState.IN_REVIEW, "review"
    assert arc.waiting_on(req) == "The board (at its meeting)"


# --- WD-BOARD-033: skipped steps say so; no follow-up once finished ----------------------


def test_a_skipped_stage_says_not_needed():
    from core.models import WorkflowEvent
    from governance.models import RecordsRequest

    obj = RecordsRequest(state="fulfilled")
    obj.pk = 987655
    WorkflowEvent.objects.create(
        workflow="records_request",
        object_id="987655",
        action="fulfil",
        from_state="submitted",
        to_state="fulfilled",
    )
    skipped = [i for i in strip(obj).items if i.status == "skipped"]
    assert [(i.label, i.detail) for i in skipped] == [("In progress", SKIPPED)]
    assert SKIPPED == "Skipped: not needed"


def test_counsel_stage_names_what_happens():
    from ledger.models import CollectionCase

    s = strip(CollectionCase(state="referred"), make_member(board=True))
    assert s.next_who.startswith("Counsel: ") and "board closes it" in s.next_who


@pytest.mark.parametrize(
    ("kind", "state", "shown"),
    [
        ("work_order", "in_progress", True),
        ("work_order", "completed", False),
        ("work_order", "closed", False),
        ("violation", "noticed", True),
        ("violation", "cured", False),
        ("collection", "open", True),
        ("collection", "closed", False),
    ],
)
def test_follow_up_date_hides_once_the_matter_is_finished(kind, state, shown):
    from django.template import Context, Template

    board = make_member(board=True)

    class Obj:
        pk = 1
        follow_up_on = datetime.date(2026, 12, 3)

    obj = Obj()
    obj.state = state
    html = Template("{% load portal %}{% follow_up_form kind obj %}").render(
        Context({"user": board, "kind": kind, "obj": obj})
    )
    assert ("Follow up" in html) is shown


# --- WD-BOARD-030: agenda stage in words ------------------------------------------------


def test_agenda_stage_says_waiting_for_a_meeting_or_its_date():
    from governance.models import Meeting
    from governance.models_agenda import AgendaItem

    item = AgendaItem(state="proposed", title="Appoint the officers")
    assert item.stage_label == "Waiting for a meeting"
    meeting = Meeting(pk=1, title="Board meeting", starts_at=timezone.now())
    item.meeting = meeting
    assert item.stage_label.startswith("On the agenda for ")
    item.state = "voting"
    assert item.stage_label == "Voting"


# --- WD-HOME-020/021, WP-HOME-020/021: the requester's view ------------------------------


def _request(w, user=None):
    from operations import services as ops

    return ops.submit_request(
        lot=w["lot"],
        request_type="general",
        subject="Pond fountain (test)",
        description="Not running",
        actor=user or w["owner"],
    )


def test_request_status_for_the_requester(w):
    from comms import threads
    from operations import services as ops
    from operations.models import OwnerRequest

    req = _request(w)
    assert ops.owner_statuses([req])[req.pk] == "Waiting for the manager"
    threads.post("request", req, body="We will check it.", actor=w["manager"])
    req = OwnerRequest.objects.unscoped("t").get(pk=req.pk)
    assert req.state == "in_progress"  # 0.86.0: the first staff reply starts it
    status = ops.owner_statuses([req])[req.pk]
    assert status.startswith("Answered ") and status.endswith(", being worked on")
    assert "answered answered" not in status.lower()
    threads.post("request", req, body="Thanks, still off.", actor=w["owner"])
    assert ops.owner_statuses([req])[req.pk] == "Waiting for the manager"


def test_my_requests_shows_one_status_and_no_due_once_answered(client, w):
    from comms import threads

    req = _request(w)
    threads.post("request", req, body="Fixed Friday.", actor=w["manager"])
    client.force_login(w["owner"])
    html = client.get(reverse("requests") + "?mine=1").content.decode()
    # 0.86.0: the first staff reply moves it to In progress.
    assert "being worked on" in html
    assert ">answered<" not in html and "Answered answered" not in html


def test_requester_page_plain_next_and_quiet_withdraw(client, w):
    req = _request(w)
    client.force_login(w["owner"])
    html = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert "We have your request. The manager answers" in html
    assert 'data-testid="withdraw-link"' in html and "Withdraw this request" in html
    assert 'data-testid="own-home-note"' not in html  # no staff note to the requester
    assert "Note for &ldquo;Withdraw&rdquo;" not in html
    # The manager sees the staff page, with no requester sentence.
    client.force_login(w["manager"])
    html = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert 'data-testid="requester-next"' not in html and "withdraw-link" not in html
    # Another home never sees it.
    client.force_login(w["stranger"])
    assert client.get(reverse("request_detail", args=[req.pk])).status_code == 404


def test_board_member_on_own_request_still_gets_the_own_matter_note(client, w):
    lot = LotFactory()
    member = make_member(board=True, lots=[lot])
    req = _request({"lot": lot}, member)
    client.force_login(member)
    html = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert 'data-testid="own-home-note"' in html


# --- WD-BOARD-038: the budget's stages; no variance before the year starts -------------


def test_budget_stepper_and_no_variance_for_a_future_year(client, w):
    from ledger.models import Budget

    future = Budget.objects.create(fiscal_year=timezone.localdate().year + 2)
    s = strip(future, w["board"])
    assert [i.label for i in s.items] == ["Draft", "Board approval", "Adopted", "Owners notified"]
    assert s.current.label == "Draft" and s.next_who.startswith("The treasurer or manager")
    future.status, future.adopted_on = "adopted", timezone.localdate()
    assert strip(future, w["board"]).current.label == "Adopted"
    future.status = "draft"
    client.force_login(w["board"])
    html = client.get(reverse("budget_detail", args=[future.pk])).content.decode()
    assert 'data-testid="stages"' in html and ">Variance<" not in html


# --- WD-BOARD-016 / WP-BOARD-026: prepare versus decide; nobody waits on themselves ----


def test_manager_prepares_contract_renewals_the_board_decides(w):
    from documents import renewals

    class Due:
        kind = renewals.CONTRACT
        title = "Lawn care (test)"
        what = "Ends"
        deadline = timezone.localdate() + datetime.timedelta(days=10)
        expired = False
        due = True
        url = "/x/"

    import unittest.mock as mock

    # D205 (0.91.0): My items reads every tracked item and keeps the due ones.
    with mock.patch.object(renewals, "tracked", return_value=[Due()]):
        board = renewals.my_items(w["board"])
        manager = renewals.my_items(w["manager"])
    assert board[0].detail.startswith("Decide: renew, cancel or let it end")
    assert manager[0].detail.startswith("Prepare for the board:") and manager[0].tone == "info"
    assert not policy.can(w["manager"], "renewals.decide")


@pytest.mark.usefixtures("fixed_day")
def test_manager_is_not_shown_waiting_on_the_treasurer_and_manager(w):
    from core import dashboard_zones as zones
    from ledger.models import Budget

    Budget.objects.create(fiscal_year=timezone.localdate().year + 1)
    roles = lambda user: {r["role"] for r in zones.waiting_on_others(user, [])}  # noqa: E731
    assert zones.ROLE_BUDGET not in roles(w["manager"])
    assert zones.ROLE_BUDGET in roles(w["board"])
    assert zones.ROLE_ARC not in roles(w["reviewer"])
