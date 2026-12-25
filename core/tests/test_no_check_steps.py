"""Three small steps ask for no passkey check while signed in, until the board
switches the check on for that rule (D-SIMPLER, owner 2026-12-25): closing an
agenda topic with a reply, an owner's email or mail choice, an emailed address."""

from __future__ import annotations

import pytest
from django.urls import reverse

from comms.models import InboundEmailPerson
from comms.tests.test_inbox_ui import inbox_on, mail, world  # noqa: F401 - shared fixtures
from community import services as community
from community.models import ContactMethod
from community.tests import test_delivery_no_login as delivery
from community.tests.factories import LotFactory, make_member
from core import approval_rules as ar
from core.models import ApprovalRuleUse
from core.scoping import system_access
from core.tests.test_approval_rules import fresh, stale

pytestmark = pytest.mark.django_db


@pytest.fixture
def delivery_world(rf):
    return delivery.w.__wrapped__(rf)


def _switch_on(key):
    ar._record(key, ar.FRESH, True, actor=None, how="test")


@pytest.mark.parametrize("asked", [False, True])
def test_an_emailed_address(client, inbox_on, world, asked):  # noqa: F811
    if asked:
        _switch_on("inbox.address")
    email = mail(sender="pat.work@else.example")
    client.force_login(world["board"])
    response = client.post(
        reverse("inbox_link", args=[email.pk]),
        {"person": world["person_a"].pk, "save_address": "1"},
    )
    with system_access("t"):
        saved = ContactMethod.objects.filter(value="pat.work@else.example").exists()
    linked = InboundEmailPerson.objects.unscoped("t").filter(email=email).exists()
    assert saved is linked is not asked
    assert ("reauthenticate" in response["Location"]) is asked


@pytest.mark.parametrize("asked", [False, True])
def test_an_owners_email_or_mail_choice(delivery_world, asked):
    w = delivery_world
    if asked:
        _switch_on("community.delivery_request")
        with pytest.raises(community.StaffFreshCheckNeeded):  # the page goes to the check
            delivery._record(w, request=stale(w["board"]))
        delivery._record(w, request=fresh(w["board"]))
    else:
        delivery._record(w, request=stale(w["board"]))
    assert delivery._profile(w["casey"]).electronic_notice_consent


@pytest.mark.parametrize("asked", [False, True])
def test_closing_an_agenda_topic_with_a_reply(asked):
    from governance import agenda

    board, _other = make_member(board=True), make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Dog park", actor=owner)
    reply = agenda.propose_reply(req.agenda_item, text="Next year.", actor=board)
    if asked:
        _switch_on("agenda.reply")
        with pytest.raises(agenda.AgendaError):
            agenda.agree_reply(reply, actor=board, request=stale(board))
        agenda.agree_reply(reply, actor=board, request=fresh(board))
    else:
        agenda.agree_reply(reply, actor=board, request=stale(board))
    req.refresh_from_db()
    assert req.state == "answered"
    # Still recorded by name (and emailed to the board).
    assert ApprovalRuleUse.objects.filter(key="agenda.reply", by=board).exists()
