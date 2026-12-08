"""D180 (0.86.0, owner 2026-12-08): owner requests are private to the person
who raised them, "a bit like email". The "Share with my household" tick box
(off by default) lets the home's other owners and household members see and
follow one. The board side is unchanged."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import threads
from community import services as community
from community.models import Account, Person
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from operations import services
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db


def _contact(lot, kind):
    user = UserFactory()
    person = community.record_person(display_name=f"{kind} contact", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    person.refresh_from_db()
    enroll_totp(user)
    community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


@pytest.fixture
def w():
    lot, other = LotFactory(), LotFactory()
    owner = make_member(lots=[lot])
    co_owner = make_member(lots=[lot])
    return {
        "lot": lot,
        "other": other,
        "owner": owner,
        "co_owner": co_owner,
        "household": _contact(lot, "authorized"),
        "other_owner": make_member(lots=[other]),
        "board": make_member(board=True),
    }


def _ask(w, user=None, *, shared=False, subject="Noise next door"):
    return services.submit_request(
        lot=w["lot"],
        request_type="general",
        subject=subject,
        description="Details",
        share_with_household=shared,
        actor=user or w["owner"],
    )


def _sees(user, req) -> bool:
    return OwnerRequest.objects.for_user(user).filter(pk=req.pk).exists()


def test_a_request_is_private_to_its_raiser_by_default(w):
    req = _ask(w)
    assert req.shared_with_household is False
    assert _sees(w["owner"], req)
    assert not _sees(w["co_owner"], req)
    assert not _sees(w["household"], req)
    assert not _sees(w["other_owner"], req)
    # The board side is unchanged.
    assert _sees(w["board"], req)


def test_private_both_ways_between_co_owners_and_household(w):
    mine = _ask(w, subject="Owner's")
    theirs = _ask(w, w["co_owner"], subject="Co-owner's")
    family = _ask(w, w["household"], subject="Household's")
    assert {r.pk for r in OwnerRequest.objects.for_user(w["owner"])} == {mine.pk}
    assert {r.pk for r in OwnerRequest.objects.for_user(w["co_owner"])} == {theirs.pk}
    assert {r.pk for r in OwnerRequest.objects.for_user(w["household"])} == {family.pk}


def test_private_request_pages_are_404_for_the_household(client, w):
    req = _ask(w)
    for user in (w["co_owner"], w["household"], w["other_owner"]):
        client.force_login(user)
        assert client.get(reverse("request_detail", args=[req.pk])).status_code == 404
        response = client.post(reverse("thread_post", args=["request", req.pk]), {"body": "hi"})
        assert response.status_code == 404
        page = client.get(reverse("requests") + "?mine=1").content.decode()
        assert "Noise next door" not in page
    with pytest.raises(threads.ThreadError):
        threads.post("request", req, body="hi", actor=w["co_owner"])


def test_shared_request_is_seen_and_followed_by_the_household(
    w, django_capture_on_commit_callbacks
):
    req = _ask(w, shared=True)
    for user in (w["co_owner"], w["household"]):
        assert _sees(user, req)
        assert threads.access("request", req, user).post
    assert not _sees(w["other_owner"], req)
    # Follow: a board reply emails the raiser and the household.
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", req, body="We will look", actor=w["board"])
    to = {a for m in mail.outbox for a in m.to}
    assert {w["owner"].email, w["co_owner"].email, w["household"].email} <= to
    assert w["other_owner"].email not in to


def test_a_private_request_emails_only_its_raiser(w, django_capture_on_commit_callbacks):
    req = _ask(w)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", req, body="We will look", actor=w["board"])
    to = {a for m in mail.outbox for a in m.to}
    assert w["owner"].email in to
    assert w["co_owner"].email not in to and w["household"].email not in to


def test_view_only_contact_reads_a_shared_request_but_gets_no_email(
    w, django_capture_on_commit_callbacks
):
    viewer = _contact(w["lot"], "view_only")
    private = _ask(w, subject="Private")
    shared = _ask(w, shared=True)
    assert not _sees(viewer, private)
    assert _sees(viewer, shared) and not threads.access("request", shared, viewer).post
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", shared, body="Reply", actor=w["board"])
    assert viewer.email not in {a for m in mail.outbox for a in m.to}


def test_the_form_tick_box_is_off_by_default_and_shares_when_ticked(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("requests") + "?mine=1&new=1").content.decode()
    assert "Share with my household" in page
    assert 'name="share_with_household"' in page
    assert 'name="share_with_household" id="id_share_with_household" aria-describedby' in page
    base = {"lot": w["lot"].pk, "request_type": "general", "description": "y"}
    client.post(reverse("requests") + "?mine=1", {**base, "subject": "Kept private"})
    client.post(
        reverse("requests") + "?mine=1",
        {**base, "subject": "For everyone", "share_with_household": "on"},
    )
    with system_access("t"):
        private = OwnerRequest.objects.get(subject="Kept private")
        shared = OwnerRequest.objects.get(subject="For everyone")
    assert not private.shared_with_household and shared.shared_with_household
    detail = client.get(reverse("request_detail", args=[private.pk])).content.decode()
    assert "Private to the person who asked" in detail
    client.force_login(w["co_owner"])
    assert client.get(reverse("request_detail", args=[private.pk])).status_code == 404
    detail = client.get(reverse("request_detail", args=[shared.pk])).content.decode()
    assert "Shared with the household" in detail


def test_audit_records_the_choice_without_personal_data(w):
    from audit.models import AuditEvent

    req = _ask(w, shared=True)
    with system_access("t"):
        event = AuditEvent.objects.filter(action="request.submitted", target_id=str(req.pk)).last()
    assert event.metadata["shared"] is True
    assert "Noise" not in str(event.metadata)


def test_ownership_transfer_buyer_never_sees_the_sellers_requests(w):
    shared = _ask(w, shared=True, subject="Seller shared")
    OwnerRequest.objects.unscoped("t").filter(pk=shared.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=10)
    )
    buyer = make_member()
    with system_access("t"):
        buyer_person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer_person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    assert not _sees(buyer, shared)
    # A buyer's own private request is not the sellers' either.
    mine = services.submit_request(
        lot=w["lot"], request_type="general", subject="Buyer's", description="y", actor=buyer
    )
    assert not _sees(w["owner"], mine) and not _sees(w["co_owner"], mine)


def test_former_owner_keeps_their_own_and_shared_history_only(w):
    own = _ask(w, subject="Own")
    co_private = _ask(w, w["co_owner"], subject="Co private")
    co_shared = _ask(w, w["co_owner"], shared=True, subject="Co shared")
    OwnerRequest.objects.unscoped("t").filter(pk__in=[own.pk, co_private.pk, co_shared.pk]).update(
        created_at=timezone.now() - datetime.timedelta(days=10)
    )
    buyer = make_member()
    with system_access("t"):
        buyer_person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer_person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    seller = w["owner"]
    assert _sees(seller, own)
    assert _sees(seller, co_shared)
    assert not _sees(seller, co_private)
    # Former owners read only.
    assert not threads.access("request", own, seller).post


def test_board_member_co_owner_cannot_post_on_a_private_household_request(w):
    """A board member who lives at the home is on their own matter (D65): the
    owner side only, and never on a co-owner's private request."""
    board_co_owner = make_member(board=True, lots=[w["lot"]])
    req = _ask(w)
    acc = threads.access("request", req, board_co_owner)
    assert not acc.post and not acc.post_internal
    shared = _ask(w, shared=True)
    acc = threads.access("request", shared, board_co_owner)
    assert acc.post and not acc.post_internal


def test_requests_made_from_email_stay_private(w):
    with system_access("t"):
        person = Person.objects.get(user=w["owner"])
    manager = w["board"]
    req = services.submit_request_for_person(
        person=person,
        lot=w["lot"],
        request_type="general",
        subject="From email",
        description="y",
        actor=manager,
    )
    assert not req.shared_with_household
    assert not _sees(w["co_owner"], req)


def test_existing_requests_are_private_after_the_migration():
    """The migration adds the field with default False: every request made
    before 0.86.0 is private to its raiser (handback, changelog)."""
    from operations.models import OwnerRequest as Model

    field = Model._meta.get_field("shared_with_household")
    assert field.default is False
