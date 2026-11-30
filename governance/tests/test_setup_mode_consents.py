"""Initial setup mode on a test system (owner, 2026-11-30, "just for testing
purposes"): a board written consent is signed only by the board members who
have a portal login with a second factor when it is proposed. On production
setup mode changes nothing here: every seated board member signs (D124)."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail

from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import features, setup_mode
from core.policy import SYSTEM
from governance import agenda
from governance.models import AgendaItem, BoardDecision
from ledger import year_end
from ledger.models import ReserveMinimum

pytestmark = pytest.mark.django_db

JAN = datetime.datetime(2027, 1, 10, 15, tzinfo=datetime.UTC)


@pytest.fixture
def test_system(settings):
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "local"
    setup_mode.start(reason="fresh install")
    assert setup_mode.on() and setup_mode.reentry_allowed()


@pytest.fixture
def reserves():
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    features.set_feature("reserves", True, actor=SYSTEM)


def _member(*, login=True):
    """A seated board member; without ``login`` they have no second factor
    (an invited member who has not finished signing up)."""
    return make_member(board=True, lots=[LotFactory()], mfa=login)


def _minimum_item(by, cents=150000):
    prop = year_end.propose_minimum(fiscal_year=2026, amount_cents=cents, actor=by)
    agenda.sync_sources()
    return AgendaItem.objects.unscoped("t").get(
        source_key=year_end.SOURCE[prop.step], source_id=prop.pk
    )


def test_the_only_member_with_a_login_sets_the_reserve_minimum_alone(
    test_system, reserves, django_capture_on_commit_callbacks
):
    me = _member()
    _member(login=False)
    _member(login=False)
    with time_machine.travel(JAN, tick=False):
        item = _minimum_item(me)
        decision = agenda.send(item, path="consent", actor=me)
        assert decision.setup_seated == 3 and len(decision.eligible) == 1
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            agenda.sign(decision, approve=True, fresh=True, actor=me)
    item.refresh_from_db()
    assert item.state == "recorded" and item.resolution is not None
    assert ReserveMinimum.objects.filter(amount_cents=150000).exists()
    assert "in initial setup mode on a test system" in item.resolution.citation
    assert "(1 of 3 seated)" in item.resolution.citation
    assert any("setup mode" in m.subject.lower() for m in mail.outbox)
    sent = AuditEvent.objects.get(action="agenda.sent", metadata__item_id=item.pk)
    assert sent.metadata["setup_mode"] is True and sent.metadata["seated"] == 3
    decided = AuditEvent.objects.get(action="agenda.decided")
    assert decided.metadata["signers"] == 1 and decided.metadata["seated"] == 3


def test_two_members_with_logins_both_sign_and_the_third_is_not_asked(test_system, reserves):
    a, b, c = _member(), _member(), _member(login=False)
    with time_machine.travel(JAN, tick=False):
        decision = agenda.send(_minimum_item(a), path="consent", actor=a)
        assert sorted(decision.eligible) == sorted([a.person.pk, b.person.pk])
        with pytest.raises(agenda.AgendaError, match="Only the board members asked"):
            agenda.sign(decision, approve=True, fresh=True, actor=c)
        item = agenda.sign(decision, approve=True, fresh=True, actor=a)
        assert item.state != "recorded"  # still needs b
        item = agenda.sign(decision, approve=True, fresh=True, actor=b)
    assert item.state == "recorded"


def test_the_list_is_fixed_when_the_consent_is_sent(test_system, reserves):
    from allauth.mfa.models import Authenticator

    a, late = _member(), _member(login=False)
    with time_machine.travel(JAN, tick=False):
        decision = agenda.send(_minimum_item(a), path="consent", actor=a)
        # The late member finishes signing up and setup mode ends: no change.
        from community.tests.factories import enroll_totp

        enroll_totp(late)
        assert Authenticator.objects.filter(user=late).exists()
        setup_mode.end_early(actor=a)
        with pytest.raises(agenda.AgendaError):
            agenda.sign(decision, approve=True, fresh=True, actor=late)
        item = agenda.sign(decision, approve=True, fresh=True, actor=a)
    assert item.state == "recorded"
    decision.refresh_from_db()
    assert decision.eligible == [a.person.pk]


def test_production_setup_mode_still_needs_every_seated_member(settings, reserves):
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    setup_mode.start(reason="fresh install")
    a, b = _member(), _member(login=False)
    with time_machine.travel(JAN, tick=False):
        decision = agenda.send(_minimum_item(a), path="consent", actor=a)
        assert decision.setup_seated == 0
        assert sorted(decision.eligible) == sorted([a.person.pk, b.person.pk])
        item = agenda.sign(decision, approve=True, fresh=True, actor=a)
    assert item.state != "recorded"


def test_outside_setup_mode_every_seated_member_signs(settings, reserves):
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "local"
    a, _b = _member(), _member(login=False)
    assert not setup_mode.on()
    with time_machine.travel(JAN, tick=False):
        decision = agenda.send(_minimum_item(a), path="consent", actor=a)
    assert decision.setup_seated == 0 and len(decision.eligible) == 2


def test_nobody_with_a_login_who_may_vote_refuses_to_send(test_system, reserves, monkeypatch):
    a, other = _member(), _member(login=False)
    with time_machine.travel(JAN, tick=False):
        item = _minimum_item(a)
        # a abstains (own matter): the only one left has no login.
        monkeypatch.setattr(agenda, "voters", lambda it: ([other.person], [a.person]))
        with pytest.raises(agenda.AgendaError, match="portal login"):
            agenda.send(item, path="consent", actor=a)
    assert not BoardDecision.objects.exists()


def test_open_meeting_kinds_still_need_a_meeting(test_system):
    from governance.tests.test_board_agenda import _budget, _item_for

    a = _member()
    _budget(a)
    item = _item_for("budget")
    with pytest.raises(agenda.AgendaError, match="meeting owners may attend"):
        agenda.send(item, path="consent", actor=a)


def test_the_consent_page_names_who_signs(client, test_system, reserves):
    a = _member()
    _member(login=False)
    with time_machine.travel(JAN, tick=False):
        item = _minimum_item(a)
        agenda.send(item, path="consent", actor=a)
        client.force_login(a)
        page = client.get(f"/board/agenda/{item.pk}/").content.decode()
    signers = page.split('data-testid="setup-signers"', 1)[1].split("</p>", 1)[0]
    assert "you" in signers and "the only board member with a login" in signers
    assert "1 of 2 seated" in signers
