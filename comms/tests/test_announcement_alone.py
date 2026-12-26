"""An announcement by mail and every other notice: its writer sends it, the cost
shown first (D-SIMPLER, D-ASK, owner 2026-12-25)."""

from __future__ import annotations

from unittest import mock

import pytest
from django.urls import reverse

from comms import owner_comms, print_mail
from comms.models import CommunicationKind, Mailing, OwnerCommunication
from comms.tests.test_announcement_preview import FORM, _no_worker, _post  # noqa: F401
from comms.tests.test_owner_comms_083 import _titles
from comms.tests.test_papermail import w  # noqa: F401 - the shared community fixture
from comms.tests.test_prelaunch_send import production  # noqa: F401
from community.tests.factories import make_member
from core import approval_rules as ar
from core import security_level
from core.models import ApprovalRuleUse
from core.scoping import system_access
from core.tests.test_approval_rules import fresh, stale

pytestmark = pytest.mark.django_db


def _comm():
    with system_access("t"):
        return OwnerCommunication.objects.get(kind="announcement")


def test_the_writer_sees_the_cost_and_sends_it(client, w):  # noqa: F811
    client.force_login(w["board"])
    with (
        mock.patch.object(print_mail, "provider", return_value="postgrid"),
        mock.patch.object(print_mail, "price", return_value=125),
        mock.patch.object(print_mail, "service_ready", return_value=(True, "")),
    ):
        response = client.post(reverse("announcements"), FORM, follow=True)
        page = response.content.decode()
    comm = _comm()
    assert "press Send it" in page
    assert 'data-testid="announcement-cost"' in page
    assert "4 letters" in page and "$5.00" in page  # 4 paper homes at $1.25
    assert 'data-testid="approve-notice"' in page and "Send it" in page
    assert any(t.startswith("Send ") for t in _titles(w["board"]))
    with system_access("t"):
        assert not Mailing.objects.exists()  # seeing it sends nothing
    # Alone it needs a check from the last half hour; then it goes, recorded by name.
    with pytest.raises(owner_comms.CommunicationError, match="onfirm it's you"):
        owner_comms.approve(comm, actor=w["board"], request=stale(w["board"]))
    st = owner_comms.approve(comm, actor=w["board"], request=fresh(w["board"]))
    assert st.state == owner_comms.SENT and st.release.mailing_id
    assert ApprovalRuleUse.objects.filter(key=owner_comms.ANNOUNCEMENT_RULE, by=w["board"]).exists()


def test_without_a_mail_service_the_letters_are_counted_without_a_price(client, w):  # noqa: F811
    client.force_login(w["board"])
    _post(client, FORM)
    with mock.patch.object(print_mail, "provider", return_value=print_mail.SELF):
        cost = owner_comms.sending_cost(_comm())
    assert (cost["letters"], cost["cents"]) == (4, None) and cost["pages"] >= 1
    # One chosen but not switched on or connected yet: no price either.
    with mock.patch.object(print_mail, "provider", return_value="postgrid"):
        assert owner_comms.sending_cost(_comm())["cents"] is None


def test_the_managers_announcement_waits_for_a_board_member(client, w):  # noqa: F811
    client.force_login(w["manager"])
    page = client.post(reverse("announcements"), FORM, follow=True).content.decode()
    assert "press Send it" not in page
    comm = _comm()
    url = reverse("owner_communication_approve", args=[comm.pk])
    assert client.post(url).status_code == 403
    assert owner_comms.approve(comm, actor=w["board"]).state == owner_comms.SENT


def test_the_board_can_ask_for_a_second_reader_and_high_does(client, w):  # noqa: F811
    make_member(board=True)  # a board of one would fall back to them
    client.force_login(w["board"])
    _post(client, FORM)
    comm = _comm()
    assert owner_comms.approval_refusal(comm, w["board"], fresh(w["board"])) is None
    ar._record(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS, ar.OTHER, actor=None, how="test")
    assert "another board member" in owner_comms.approval_refusal(
        comm, w["board"], fresh(w["board"])
    )
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-testid="approve-notice"' not in page
    ar.forget()
    security_level.set_initial(security_level.HIGH)
    ar.forget()
    assert ar.preset(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS, ar.HIGH) == ar.TWO


def test_no_communication_needs_a_second_approval():
    for kind in CommunicationKind.values:
        rule = owner_comms.rule_of(OwnerCommunication(kind=kind))
        light = kind == CommunicationKind.ANNOUNCEMENT
        assert rule == (owner_comms.ANNOUNCEMENT_RULE if light else owner_comms.RULE)
        assert ar.starter_may_approve(rule)
    for rule in (owner_comms.PRELAUNCH_RULE, "board_letter.approve", "board_letters.agree"):
        assert ar.starter_may_approve(rule), rule
    # Who may open sign-ups past the message hold is no communication: two people still.
    assert ar.needs_second("mail_hold.signups_open")


def test_what_the_board_set_for_notices_still_holds_for_announcements():
    """The announcement rule was split from the notices' (0.199.0)."""
    ar._record(owner_comms.RULE, ar.APPROVERS, ar.TWO, actor=None, how="test")
    ar.forget()
    assert ar.value(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS) == ar.TWO
    assert ar.recorded(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS)
    ar._record(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS, ar.ONE, actor=None, how="test")
    ar.forget()
    assert ar.value(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS) == ar.ONE
    assert ar.value(owner_comms.RULE, ar.APPROVERS) == ar.TWO


def test_a_preset_gives_announcements_their_own_value(w):  # noqa: F811
    """Also when they already had it, borrowed from the notices' rule the preset changes."""
    make_member(board=True)
    ar._record(owner_comms.RULE, ar.APPROVERS, ar.TWO, actor=None, how="test")
    ar._record(owner_comms.PRELAUNCH_RULE, ar.APPROVERS, ar.ONE, actor=None, how="test")
    ar.forget()
    ar.apply_preset(ar.HIGH, actor=w["board"], request=fresh(w["board"]))
    ar._record(owner_comms.RULE, ar.APPROVERS, ar.ONE, actor=None, how="test")
    ar.forget()
    # The notices' rule changes afterward; the announcements keep what the preset gave them.
    assert ar.value(owner_comms.RULE, ar.APPROVERS) == ar.ONE
    assert ar.value(owner_comms.ANNOUNCEMENT_RULE, ar.APPROVERS) == ar.TWO


def test_a_pre_launch_send_is_its_writers_too(client, production, w):  # noqa: F811
    client.force_login(w["board"])
    data = {k: v for k, v in FORM.items() if k != "also_mail"} | {"prelaunch": "on"}
    page = client.post(reverse("announcements"), data, follow=True).content.decode()
    assert "press Send it" in page and 'data-send-word="SEND"' in page
    assert owner_comms.approval_refusal(_comm(), w["board"], fresh(w["board"])) is None
