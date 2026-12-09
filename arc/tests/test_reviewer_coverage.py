"""ARC reviewer coverage (backlog, 0.47.0 simulation): when the applicant is
one of two reviewers and the other is their neighbor, nobody may decide.
check_coverage and the board's My items ask for another reviewer, naming the
request by number; owners never see it."""

import pytest
from django.core.management import call_command
from django.urls import reverse

from arc import services
from arc.models import ArcState
from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.my_items import items_for

pytestmark = pytest.mark.django_db

TITLE = "ARC request #{pk} needs another reviewer"  # 0.88.0: "(X of Y eligible)" follows


@pytest.fixture
def c():
    """Two reviewers: the applicant (home A) and the owner next door (home B)."""
    home, next_door, elsewhere = LotFactory(), LotFactory(), LotFactory()
    board = make_member(board=True)
    community.set_rule(key="arc.review_days", value="45", citation="Declaration §9.3", actor=board)
    return {
        "home": home,
        "next_door": next_door,
        "applicant": make_member(lots=[home], roles=[Role.ARC_REVIEWER]),
        "neighbor": make_member(lots=[next_door], roles=[Role.ARC_REVIEWER]),
        "other_owner": make_member(lots=[elsewhere]),
        "b1": board,
        "b2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _request(c, state="in_review"):
    req = services.create_request(
        lot=c["home"], title="Rear deck", description="12 by 16 ft", actor=c["applicant"]
    )
    services.ARC.apply(req, "submit", actor=c["applicant"])
    services.set_affected_lots(req, [c["next_door"]], actor=c["manager"])
    if state == "in_review":
        services.ARC.apply(req, "accept", actor=c["manager"])
    req.refresh_from_db()
    return req


def _warnings(user, req):
    return [i for i in items_for(user) if i.title.startswith(TITLE.format(pk=req.pk))]


@pytest.mark.parametrize("state", ["submitted", "in_review"])
def test_the_board_is_asked_for_a_third_reviewer(c, state):
    req = _request(c, state)
    assert req.state == state
    assert services.reviewer_shortfalls() == [(req, 0, 2)]
    for board in (c["b1"], c["b2"]):
        (item,) = _warnings(board, req)
        assert item.area == "Setup" and item.tone == "warning"
        assert item.url == reverse("arc_detail", args=[req.pk])
        assert item.action_url == reverse("people")
        assert "(0 of 2 eligible)" in item.title and "Appoint another ARC reviewer" in item.detail


def test_the_warning_goes_once_a_third_eligible_reviewer_is_appointed(c):
    req = _request(c)
    assert _warnings(c["b1"], req)
    # One more is still short of two.
    make_member(roles=[Role.ARC_REVIEWER])
    assert services.reviewer_shortfalls() == [(req, 1, 2)]
    (item,) = _warnings(c["b1"], req)
    assert "(1 of 2 eligible)" in item.title
    # A reviewer who lives next door is recused too, so does not help.
    make_member(lots=[c["next_door"]], roles=[Role.ARC_REVIEWER])
    assert services.reviewer_shortfalls() == [(req, 1, 2)]
    make_member(roles=[Role.ARC_REVIEWER])
    assert services.reviewer_shortfalls() == []
    assert not _warnings(c["b1"], req)


def test_generic_more_decisions_required_than_eligible(c):
    """Not only the two-reviewer case: three required, two eligible."""
    community.set_rule(
        key="arc.approvals_required", value="3", citation="Declaration §9.3", actor=c["b1"]
    )
    make_member(roles=[Role.ARC_REVIEWER])
    make_member(roles=[Role.ARC_REVIEWER])
    req = _request(c)
    assert services.reviewer_shortfalls() == [(req, 2, 3)]
    assert _warnings(c["b1"], req)


def test_never_shown_to_owners_reviewers_or_the_manager(c, client):
    req = _request(c)
    for who in ("applicant", "neighbor", "other_owner", "manager"):
        assert not _warnings(c[who], req), who
        client.force_login(c[who])
        page = client.get(reverse("my_items"))
        assert TITLE.format(pk=req.pk) not in page.content.decode()
    client.force_login(c["b1"])
    assert TITLE.format(pk=req.pk) in client.get(reverse("my_items")).content.decode()


def test_cross_owner_access_is_unaffected(c, client):
    req = _request(c)
    client.force_login(c["other_owner"])
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    client.force_login(c["applicant"])
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 200


def test_closed_and_referred_requests_are_left_out(c):
    from arc.tests.test_two_votes_send_back import near_deadline

    req = _request(c)
    # Referred to the board meeting (near the deadline): the board decides it there.
    if req.state == ArcState.IN_REVIEW:
        near_deadline(req)
    assert services.refer_short_requests() == 1
    assert services.reviewer_shortfalls() == []
    assert not _warnings(c["b1"], req)
    # A draft is not yet the committee's.
    services.create_request(
        lot=c["home"], title="Shed", description="8 by 10 ft", actor=c["applicant"]
    )
    assert services.reviewer_shortfalls() == []
    assert ArcState.DRAFT not in services.COMMITTEE_STATES


def test_check_coverage_names_the_request_by_number_only(c, capsys):
    req = _request(c)
    events = AuditEvent.objects.count()
    call_command("check_coverage")
    out = capsys.readouterr().out
    assert f"ARC request #{req.pk}: 0 eligible reviewer(s), 2 decisions required" in out
    # No title, name or address; nothing audited.
    assert "Rear deck" not in out and c["home"].label not in out
    for user in (c["applicant"], c["neighbor"]):
        assert user.email not in out
    assert AuditEvent.objects.count() == events
