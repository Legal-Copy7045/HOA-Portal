"""Invitations while owner sign-ups are closed, and letters nobody mailed
(D-GOLIVE-FIXES, go-live rehearsal 2026-12-25): what the pre-launch message
hold would stop is refused and never recorded or shown as sent."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts import rollout, services
from accounts.models import Invitation, InvitationChannel
from comms import mailhold
from comms.models import MailHold
from community import services as community
from community.tests.factories import LotFactory, days_ago, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _defer():
    with mock.patch("accounts.tasks.send_invitation.defer") as defer:
        yield defer


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""


@pytest.fixture
def board():
    return make_member(board=True, email="board.a@example.com")


def _owner(name, email):
    person = community.record_person(display_name=name, email=email, actor=SYSTEM)
    community.record_ownership(
        person=person, lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    return person


def _open_signups():
    MailHold.get()
    MailHold.objects.update(signups_open=True)


def _count():
    with system_access("t"):
        return Invitation.objects.count()


def _status(person):
    return next(e for e in rollout.overview().owners if e["person"].pk == person.pk)


def test_an_owner_is_not_invited_while_sign_ups_are_closed(production, board):
    owner = _owner("Pat Imaginary", "pat.i@example.com")
    with pytest.raises(services.SignupsClosed, match="sign-ups are still closed"):
        services.create_invitation(person=owner, actor=board)
    assert _count() == 0 and rollout.sent_today() == 0
    _open_signups()
    services.create_invitation(person=owner, actor=board)
    assert _count() == 1


def test_a_board_member_without_a_login_is_still_invited(production, board):
    from community.models import BoardSeat

    member = community.record_person(
        display_name="Robin Madeup", email="robin.m@example.com", actor=SYSTEM
    )
    with system_access("t"):
        BoardSeat.objects.create(person=member, seat_type="owner_elected", term_start=days_ago(3))
    assert not mailhold.invitation_held("robin.m@example.com")
    services.create_invitation(person=member, actor=board)
    assert _count() == 1


def test_a_batch_counts_them_as_not_sent(production, board):
    people = [_owner("Pat Imaginary", "pat.i@example.com"), _owner("Sam Madeup", "s@example.com")]
    result = rollout.send_batch([p.pk for p in people], actor=board)
    assert (result.sent, result.skipped, result.closed) == (0, 0, 2)
    assert services.invite_everyone(actor=board) == 0
    assert {_status(p)["status"] for p in people} == {"not_invited"}


def test_no_reminder_and_the_old_link_stays(production, board):
    owner = _owner("Pat Imaginary", "pat.i@example.com")
    _open_signups()
    inv = services.create_invitation(person=owner, actor=board)
    with system_access("t"):
        Invitation.objects.filter(pk=inv.pk).update(token_hash="a" * 64)
    MailHold.objects.update(signups_open=False)
    with pytest.raises(services.SignupsClosed):
        services.resend_invitation(inv, actor=board, reminder=True)
    with system_access("t"):
        assert Invitation.objects.get(pk=inv.pk).token_hash == "a" * 64


def test_the_page_says_so_and_its_batch_buttons_are_off(client, production, board):
    owner = _owner("Pat Imaginary", "pat.i@example.com")
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-testid="signups-closed"' in page and reverse("mail_hold") + "#signups" in page
    assert '<button type="submit" class="secondary" disabled>Invite everyone' in page
    after = client.post(reverse("invitations"), {"action": "invite_all"}, follow=True)
    assert b"sent." not in after.content.split(b'id="invite-many"')[0]
    assert b"sign-ups are still closed" in after.content
    after = client.post(
        reverse("rollout_send"), {"person": [owner.pk], "confirm": "yes"}, follow=True
    )
    assert b"1 not sent." in after.content and b"on the way" not in after.content
    after = client.post(reverse("invite_person", args=[owner.pk]), follow=True)
    assert b"Nothing was sent." in after.content
    _open_signups()
    assert b'data-testid="signups-closed"' not in client.get(reverse("rollout")).content


def test_nothing_changes_away_from_the_live_portal(board):
    services.create_invitation(person=_owner("Pat Imaginary", "p@example.com"), actor=board)
    assert not rollout.signups_closed() and _count() == 1


def test_a_buyer_is_told_apart_from_a_refused_one(production, board):
    from community import transfer_flow

    assert "sign-ups are still closed" in transfer_flow.HOW_BUYER["closed"]


# --- 5. A letter nobody mailed -------------------------------------------------------------


def test_a_letter_counts_as_invited_only_once_it_is_mailed(client, board):
    features.set_feature("paper_invitations", True, actor=board)
    owner = _owner("Morgan Paperless", "")
    rollout.print_letters([owner.pk], actor=board)
    entry = _status(owner)
    assert entry["status"] == "letter_ready" and entry["label"] == "Letter not mailed yet"
    assert entry["can_letter"]
    ov = rollout.overview()
    assert ov.counts["invited"] == 0 and ov.counts["letter_ready"] == 1
    client.force_login(board)
    page = client.get(reverse("rollout") + "?status=letters").content.decode()
    assert "1 with a letter not mailed yet" in page and "Morgan Paperless" in page
    rollout.record_mailed([entry["invitation"].pk], actor=board)
    assert _status(owner)["status"] == "invited"


def test_an_opened_or_expired_letter_is_not_waiting_to_be_mailed():
    now = timezone.now()

    def status(**kw):
        inv = Invitation(
            channel=InvitationChannel.PAPER,
            expires_at=kw.pop("expires_at", now + datetime.timedelta(days=5)),
            **kw,
        )
        return rollout.owner_status(
            has_login=False, has_email=False, bouncing=False, invitation=inv, now=now
        )

    assert status() == "letter_ready"
    assert status(opened_at=now) == "opened"
    assert status(expires_at=now - datetime.timedelta(days=1)) == "no_email"


# --- What the reviews found ----------------------------------------------------------------


def test_one_queued_before_sign_ups_closed_is_canceled_not_lost(production, board):
    owner = _owner("Pat Imaginary", "pat.i@example.com")
    _open_signups()
    inv = services.create_invitation(person=owner, actor=board)
    MailHold.objects.update(signups_open=False)
    assert services.send_invitation_email(inv.pk) is False
    with system_access("t"):
        inv.refresh_from_db()
    assert inv.sent_at is None and inv.status == "revoked"
    assert _status(owner)["status"] == "not_invited"


def test_an_owner_cannot_invite_a_co_owner_while_closed(production):
    from accounts import home_signup

    lot = LotFactory()
    me = make_member(lots=[lot], email="me.owner@example.com")
    other = community.record_person(
        display_name="Pat Imaginary", email="pat.i@example.com", actor=SYSTEM
    )
    community.record_ownership(person=other, lot=lot, start_date=days_ago(30), actor=SYSTEM)
    with pytest.raises(home_signup.HomeSignupError, match="opens sign-ups"):
        home_signup.invite_co_owner(me, other.pk)
    assert _count() == 0


def test_a_buyers_invitation_waits_for_sign_ups(production, board):
    from community import transfer_flow

    owner = _owner("Pat Imaginary", "pat.i@example.com")
    assert transfer_flow.buyer_how(owner) == "closed"
    with system_access("t"):
        lot_id = owner.ownerships.first().lot_id
    with mock.patch("community.transfer_flow._queue") as queue:
        transfer_flow.send_queued(lot_id, [owner.pk], board.pk, attempt=1)
    assert queue.call_args[0][1] == [owner.pk]
    # Not tried again after the last day: My items asks the board, once sign-ups are open.
    with mock.patch("community.transfer_flow._queue") as queue:
        transfer_flow.send_queued(lot_id, [owner.pk], board.pk, attempt=transfer_flow.QUEUE_DAYS)
    assert not queue.called and transfer_flow._invitation_items(board) == []
    _open_signups()
    (item,) = transfer_flow._invitation_items(board)
    assert "Pat Imaginary" in item.title and item.url == reverse("rollout") + "?status=needs"
    services.create_invitation(person=owner, actor=board)
    assert transfer_flow._invitation_items(board) == []
    with system_access("t"):  # run out: invited all the same
        Invitation.objects.update(expires_at=timezone.now() - datetime.timedelta(days=1))
    assert transfer_flow._invitation_items(board) == []


def test_a_letter_nobody_mailed_is_not_a_slow_sign_up(board):
    features.set_feature("paper_invitations", True, actor=board)
    owner = _owner("Morgan Paperless", "")
    rollout.print_letters([owner.pk], actor=board)
    with system_access("t"):
        Invitation.objects.update(created_at=timezone.now() - datetime.timedelta(days=20))
    assert rollout.stale_person_ids() == []
    with system_access("t"):
        Invitation.objects.update(mailed_at=timezone.now())
    assert rollout.stale_person_ids() == [owner.pk]


@pytest.mark.parametrize(
    ("post", "status"), [("service", "invited"), ("service_queued", "letter_ready")]
)
def test_only_a_letter_the_service_took_counts(board, post, status):
    features.set_feature("paper_invitations", True, actor=board)
    owner = _owner("Morgan Paperless", "")
    sent = {"mailing_id": 1, "post": post}
    with mock.patch("comms.document_send.send", return_value=sent):
        assert rollout.mail_letters([owner.pk], actor=board)["sent"] == 1
    assert _status(owner)["status"] == status


def test_someone_with_an_email_by_now_is_invited_by_email_instead(client, board):
    """A letter was printed and never mailed; then their email came."""
    features.set_feature("paper_invitations", True, actor=board)
    person = _owner("Casey Paperless", "")
    rollout.print_letters([person.pk], actor=board)
    with system_access("t"):
        type(person).objects.filter(pk=person.pk).update(email="casey@example.com")
    entry = _status(person)
    assert entry["status"] == "letter_ready" and entry["can_email"] and not entry["can_letter"]
    # Not while that letter is in Paper mail: its code would stop on the way.
    with mock.patch("comms.document_send.mailed_since", return_value=True):
        assert not _status(person)["can_email"]
        client.force_login(board)
        page = client.get(reverse("rollout")).content.decode()
        assert "mark it there as not sent" in page and "Choose them to print" not in page
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert "They have an email now" in page
    assert f'name="person" value="{person.pk}"' in page
    # "Invite everyone not yet invited (1)" invites the one it counts.
    assert services.invite_everyone(actor=board) == 1
    assert _status(person)["status"] == "invited"
