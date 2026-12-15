"""Every generated letter can go through the print-and-mail service
(D-LETTERS-MAIL, owner 2026-12-12): who may Send by paper mail an ARC decision
letter, per persona. ARC reviewers, the board and the manager may; the
applicant and everyone else may not (out of scope is 404), and nothing is
mailed for them."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

MAY = ["arc_reviewer", "president", "manager"]
MAY_NOT = ["two_lots", "tenant", "committee_member", "sysadmin", "sole_owner"]


@pytest.fixture
def service(settings, monkeypatch, world):
    from comms import postgrid
    from comms.tests.test_print_mail import TEST_KEY, FakePostGrid
    from core import features
    from core.policy import SYSTEM
    from operations import services as ops

    settings.POSTGRID_API_KEY = TEST_KEY
    monkeypatch.setattr(postgrid, "transport", FakePostGrid())
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    ops.save_category(code="5350", name="Postage", actor=world.user("president"))


@pytest.fixture
def decided(world):
    from arc import services as arc
    from arc.models import ArcState
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(key="arc.approvals_required", value="1", citation="Decl. 9.3", actor=SYSTEM)
    owner = world.user("two_lots")
    req = arc.create_request(
        lot=world["two_lots"].lot, title="Rear deck (persona)", description="12 x 16", actor=owner
    )
    arc.ARC.apply(req, "submit", actor=owner)
    req = arc.ARC.apply(req, "accept", actor=world.user("manager"))
    decision = arc.decide(
        req, outcome=ArcState.APPROVED, reasons="Fits", actor=world.user("arc_reviewer")
    )
    return req, decision


def _mailings(decision) -> int:
    from comms.models import Mailing
    from core.scoping import system_access

    with system_access("persona letters"):
        return Mailing.objects.filter(
            shared_values__document__kind="arc_decision",
            shared_values__document__key=str(decision.pk),
        ).count()


@pytest.mark.scenario("arc.letter_mail")
@pytest.mark.parametrize("who", MAY)
def test_reviewers_the_board_and_the_manager_mail_the_arc_letter(world, as_, service, decided, who):
    req, decision = decided
    page = as_(who).get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="send-mail"' in page
    response = as_(who).post(
        reverse("document_send", args=["arc_decision", decision.pk]),
        {"channel": "mail", "mail_class": "first_class"},
    )
    assert response.status_code == 302
    assert _mailings(decision) == 1


@pytest.mark.scenario("arc.letter_mail")
@pytest.mark.parametrize("who", MAY_NOT)
def test_others_cannot_mail_the_arc_letter(world, as_, effects, service, decided, who):
    _req, decision = decided
    effects.mark()
    response = as_(who).post(
        reverse("document_send", args=["arc_decision", decision.pk]),
        {"channel": "mail", "mail_class": "first_class"},
    )
    assert response.status_code in (302, 403, 404), f"{who}: {response.status_code}"
    assert _mailings(decision) == 0
