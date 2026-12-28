"""Full review 1228, finding A1: an invitation sent to a duplicate record never makes
a login on the record merged away. The merge moves the open invitation to the kept
record when it is good there, and closes it otherwise. Fictional data only."""

import datetime
import re
import time
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import services
from accounts.models import Invitation, InvitationChannel, User
from audit.models import AuditEvent
from community import merges
from community import services as community
from community.models import Ownership, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

FRESH = {"method": "mfa", "type": "totp"}


def _req(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {"account_authentication_methods": [{**FRESH, "at": time.time()}]}
    return request


def _invite(person, actor):
    with mock.patch("accounts.tasks.send_invitation.defer"):
        invitation = services.create_invitation(person=person, actor=actor)
    mail.outbox = []
    services.send_invitation_email(invitation.pk)
    return invitation, re.search(r"/invite/([^/\s]+)/", mail.outbox[-1].body).group(1)


def _merge(dup, keeper, board, board2, rf):
    proposal = merges.propose("merge", dup, keeper, actor=board, request=_req(rf, board))
    return merges.decide(proposal, decision="approve", actor=board2, request=_req(rf, board2))


def _person(pk):
    with system_access("t"):
        return Person.objects.get(pk=pk)


def _login_of(email):
    with system_access("t"):
        user = User.objects.filter(email=email).first()
        linked = Person.objects.filter(user=user).first() if user else None
        owns = Ownership.objects.active().filter(person=linked).exists() if linked else False
    return user, linked, owns


def _in_days(n):
    return timezone.now() + datetime.timedelta(days=n)


def _two_boards():
    return make_member(board=True), make_member(board=True)


def _keeper(email="dana.reed@example.org"):
    keeper = community.record_person(display_name="Dana M. Reed", email=email, actor=SYSTEM)
    community.record_ownership(
        person=keeper, lot=LotFactory(), start_date=days_ago(400), actor=SYSTEM
    )
    return keeper


def _dup(email="dana.reed@example.org"):
    # The register had her twice. Where both rows carry one address the second is
    # written directly: the page refuses an address already in use.
    dup = community.record_person(display_name="Dana Reed", email="", actor=SYSTEM)
    with system_access("t"):
        Person.objects.filter(pk=dup.pk).update(email=email)
    return _person(dup.pk)


def test_fr_old_link_signs_up_the_kept_record_same_address(client, rf):
    board, board2 = _two_boards()
    keeper, dup = _keeper(), _dup()
    invitation, token = _invite(dup, board)
    _merge(dup, keeper, board, board2, rf)
    assert _person(dup.pk).merged_into_id == keeper.pk
    with system_access("t"):
        invitation.refresh_from_db()
        assert invitation.person_id == keeper.pk and invitation.status == "pending"
        moved = AuditEvent.objects.filter(action="invite.moved").get()
    assert moved.metadata == {"person_id": keeper.pk, "from_person_id": dup.pk}

    # Dana presses the button in the invitation she already had.
    assert client.get(reverse("invite_landing", args=[token])).status_code == 302
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    user, linked, owns = _login_of("dana.reed@example.org")
    assert user is not None and linked.pk == keeper.pk and owns


def test_fr_old_link_follows_the_address_copied_by_the_merge(client, rf):
    board, board2 = _two_boards()
    keeper = _keeper(email="")
    dup = community.record_person(
        display_name="Dana Reed", email="dana.reed@example.org", actor=SYSTEM
    )
    _inv, token = _invite(dup, board)
    _merge(dup, keeper, board, board2, rf)
    assert _person(keeper.pk).email == "dana.reed@example.org"
    client.get(reverse("invite_landing", args=[token]))
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    user, linked, owns = _login_of("dana.reed@example.org")
    assert user is not None and linked.pk == keeper.pk and owns


def test_fr_closed_when_the_kept_record_has_another_address(client, rf):
    board, board2 = _two_boards()
    keeper = _keeper(email="dana.m.reed@example.org")
    dup = community.record_person(
        display_name="Dana Reed", email="dana.reed@example.org", actor=SYSTEM
    )
    invitation, token = _invite(dup, board)
    _merge(dup, keeper, board, board2, rf)
    with system_access("t"):
        invitation.refresh_from_db()
        assert invitation.person_id == dup.pk and invitation.status == "revoked"
        assert invitation.token_hash == ""
        closed = AuditEvent.objects.filter(action="invite.revoked").get()
    assert closed.metadata == {"person_id": dup.pk, "reason": "merged"}
    # The old link is refused, in plain words.
    response = client.get(reverse("invite_landing", args=[token]))
    assert response.status_code == 404
    assert "This invitation was closed" in response.content.decode()
    assert "combined the two" in response.content.decode()
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert _login_of("dana.reed@example.org")[0] is None
    # The kept record can be invited, at its own address.
    new, _token = _invite(_person(keeper.pk), board)
    assert new.person_id == keeper.pk and new.email == "dana.m.reed@example.org"


def test_fr_closed_when_the_kept_record_has_its_own_invitation(client, rf):
    board, board2 = _two_boards()
    keeper, dup = _keeper(), _dup()
    own, own_token = _invite(keeper, board)
    old, old_token = _invite(dup, board)
    _merge(dup, keeper, board, board2, rf)
    with system_access("t"):
        own.refresh_from_db()
        old.refresh_from_db()
    assert own.status == "pending" and own.person_id == keeper.pk
    assert old.status == "revoked" and old.person_id == dup.pk
    assert client.get(reverse("invite_landing", args=[old_token])).status_code == 404
    client.get(reverse("invite_landing", args=[own_token]))
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    user, linked, owns = _login_of("dana.reed@example.org")
    assert user is not None and linked.pk == keeper.pk and owns


def test_fr_a_merged_record_is_never_invited_or_signed_up(client, rf):
    """The two guards by themselves, for an invitation the merge could not have seen."""
    board, board2 = _two_boards()
    keeper = _keeper(email="dana.m.reed@example.org")
    dup = community.record_person(
        display_name="Dana Reed", email="dana.reed@example.org", actor=SYSTEM
    )
    _merge(dup, keeper, board, board2, rf)
    dup = _person(dup.pk)
    with pytest.raises(services.InvitationError, match="merged into another"):
        services.create_invitation(person=dup, actor=board)
    # A row written after the merge (never by the portal) opens nothing either.
    with system_access("t"):
        row = Invitation.objects.create(
            person=dup,
            email="dana.reed@example.org",
            expires_at=_in_days(3),
            channel=InvitationChannel.EMAIL,
        )
    assert not services.matches_record(row)
    with pytest.raises(services.InvitationError):
        services.accept_invitation(row)
    assert _login_of("dana.reed@example.org")[0] is None


def test_fr_a_home_letter_code_never_signs_up_the_merged_record(rf):
    """One printed letter per home: the duplicate's row on the code closes with the
    merge (the kept record, on the same letter, keeps its own)."""
    from core import features

    board, board2 = _two_boards()
    keeper, dup = _keeper(email=""), _dup(email="")
    with system_access("t"):
        lot = Ownership.objects.active().get(person=keeper).lot
    community.record_ownership(person=dup, lot=lot, start_date=days_ago(400), actor=SYSTEM)
    with system_access("t"):
        mine = Invitation.objects.create(
            person=keeper,
            email="",
            expires_at=_in_days(20),
            channel=InvitationChannel.PAPER,
            letter_lot=lot,
            token_hash="a" * 64,
        )
        theirs = Invitation.objects.create(
            person=dup,
            email="",
            expires_at=_in_days(20),
            channel=InvitationChannel.PAPER,
            letter_lot=lot,
            token_hash="a" * 64,
        )
    _merge(dup, keeper, board, board2, rf)
    with system_access("t"):
        mine.refresh_from_db()
        theirs.refresh_from_db()
    assert mine.status == "queued" and theirs.status == "revoked"
    assert theirs.token_hash == "a" * 64  # the letter's code still ties its owners
    with mock.patch.object(features, "enabled", return_value=True):
        assert services.matches_record(mine)
        assert not services.matches_record(theirs)


def test_fr_undoing_the_merge_closes_the_moved_invitation(client, rf):
    board, board2 = _two_boards()
    keeper, dup = _keeper(), _dup()
    invitation, token = _invite(dup, board)
    merge = _merge(dup, keeper, board, board2, rf)
    assert {"kind": "invitation", "from": invitation.pk, "to": invitation.pk} in merge.moved
    how, proposal = merges.start_undo(merge, actor=board, request=_req(rf, board))
    assert how == "proposed"
    merges.decide(proposal, decision="approve", actor=board2, request=_req(rf, board2))
    assert _person(dup.pk).merged_into_id is None
    with system_access("t"):
        invitation.refresh_from_db()
    assert invitation.status == "revoked" and invitation.person_id == keeper.pk
    assert client.get(reverse("invite_landing", args=[token])).status_code == 404
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert _login_of("dana.reed@example.org")[0] is None
