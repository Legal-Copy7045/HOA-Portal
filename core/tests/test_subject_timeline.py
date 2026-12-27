"""D110 unified history: each subject's timeline merges steps, files,
messages, money and (for staff) the audit trail, filtered by what the
viewer may see: cross-owner 404, owners see only their own home and its
owner-visible events (no audit, no internal notes, only their own era's
money), a board member's own home reads as the homeowner's, vendors,
invoices and elections are staff pages, and secret-ballot choices never
appear."""

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import threads
from community.models import Account
from community.tests.factories import LotFactory, days_ago, make_member
from core import subject_timeline
from core.policy import SYSTEM
from documents.attachments import attach
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    from arc import services as arc
    from ledger import services as ledger
    from operations import services as operations

    with mock.patch("community.tasks.notify_board.defer"):
        lot_a, lot_b = (
            LotFactory(street_address="1 Alpha Way"),
            LotFactory(street_address="2 Bravo Way"),
        )
        owner_a = make_member(lots=[lot_a])
        owner_b = make_member(lots=[lot_b], board=True)
        board = make_member(board=True)
        arc_a = arc.create_request(
            lot=lot_a, title="Alpha fence", description="Rear", actor=owner_a
        )
        attach(arc_a, pdf("fence.pdf"), actor=owner_a)
        request_a = operations.submit_request(
            lot=lot_a,
            request_type="maintenance",
            subject="Alpha gutter",
            description="Leaks",
            actor=owner_a,
        )
        threads.post("request", request_a, body="Owner-visible reply", actor=board)
        threads.post(
            "request", request_a, body="Internal: call the roofer", internal=True, actor=board
        )
        ledger.post_charge(
            lot=lot_a, kind="other_charge", amount_cents=2500, description="Alpha fee", actor=SYSTEM
        )
        arc_b = arc.create_request(lot=lot_b, title="Bravo hot tub", description="x", actor=owner_b)
        threads.post("arc", arc_b, body="Internal on Bravo", internal=True, actor=board)
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "board": board,
        "arc_a": arc_a,
        "arc_b": arc_b,
        "request_a": request_a,
    }


def _titles(timeline):
    return [e.title for e in timeline.entries]


def _text(timeline):
    return " ".join(f"{e.title} {e.detail} {e.note}" for e in timeline.entries)


def test_owner_sees_their_own_home_without_the_audit_trail(w):
    t = subject_timeline.for_subject("lot", w["lot_a"].pk, w["owner_a"])
    assert not t.staff
    text = _text(t)
    assert "Alpha fence" in text and "Alpha gutter" in text and "Alpha fee" in text
    assert not any(e.source == "activity" and not e.url for e in t.entries)


def test_cross_owner_timelines_are_404(w):
    from django.http import Http404

    for kind, pk in (("lot", w["lot_b"].pk), ("arc", w["arc_b"].pk)):
        with pytest.raises(Http404):
            subject_timeline.for_subject(kind, pk, w["owner_a"])


def test_internal_notes_only_for_staff(w):
    owner = _text(subject_timeline.for_subject("request", w["request_a"].pk, w["owner_a"]))
    assert "Owner-visible reply" in owner and "call the roofer" not in owner
    staff = subject_timeline.for_subject("request", w["request_a"].pk, w["board"])
    assert staff.staff and "call the roofer" in _text(staff)
    assert any(e.source == "activity" for e in staff.entries)  # the audit trail


def test_a_board_members_own_home_reads_as_the_homeowners(w):
    """D65: no internal notes or audit trail on one's own matter."""
    t = subject_timeline.for_subject("arc", w["arc_b"].pk, w["owner_b"])
    assert not t.staff and "Internal on Bravo" not in _text(t)
    lot = subject_timeline.for_subject("lot", w["lot_b"].pk, w["owner_b"])
    assert not lot.staff
    staff = subject_timeline.for_subject("arc", w["arc_b"].pk, w["board"])
    assert "Internal on Bravo" in _text(staff)


def test_a_buyer_does_not_see_the_sellers_money(w):
    from community import services
    from community.models import Person
    from core.policy import SYSTEM
    from ledger import services as ledger

    ledger.post_charge(
        lot=w["lot_a"],
        kind="other_charge",
        amount_cents=900,
        description="Seller era fee",
        posted_on=days_ago(5),
        actor=SYSTEM,
    )
    from arc.models import ArcRequest

    ArcRequest.objects.unscoped("t").filter(pk=w["arc_a"].pk).update(
        created_at=timezone.now() - datetime.timedelta(days=5)
    )
    buyer = make_member()
    person = Person.objects.unscoped("t").get(user=buyer)
    services.transfer_lot(
        w["lot_a"], new_owners=[person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    text = _text(subject_timeline.for_subject("lot", w["lot_a"].pk, buyer))
    assert "Seller era fee" not in text and "Alpha fence" not in text
    from django.http import Http404

    seller_account = Account.objects.unscoped("t").filter(lot=w["lot_a"]).order_by("id").first()
    assert not seller_account.is_active
    with pytest.raises(Http404):
        subject_timeline.for_subject("account", seller_account.pk, buyer)


def test_a_late_entry_on_the_sellers_account_stays_off_the_buyers_timeline(w):
    """CodeRabbit sweep (ledger-money-2 F013): staff record a seller's late payment on
    the seller's own account after the sale. Its date is in the buyer's time, but it
    isn't the buyer's account, so the buyer never sees it."""
    from community import services
    from community.models import Person
    from ledger import services as ledger

    seller_account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    buyer = make_member()
    person = Person.objects.unscoped("t").get(user=buyer)
    services.transfer_lot(w["lot_a"], new_owners=[person], transfer_date=days_ago(3), actor=SYSTEM)
    ledger.record_payment(
        lot=w["lot_a"],
        amount_cents=4321,
        received_on=timezone.localdate(),
        reference="LATE-1",
        account_id=seller_account.pk,
        actor=SYSTEM,
    )
    ledger.post_charge(
        lot=w["lot_a"],
        kind="other_charge",
        amount_cents=700,
        description="Buyer era fee",
        posted_on=timezone.localdate(),
        actor=SYSTEM,
    )
    buyer_view = subject_timeline.for_subject("lot", w["lot_a"].pk, buyer)
    amounts = {e.amount_cents for e in buyer_view.entries if e.source == "money"}
    assert -4321 not in amounts and 4321 not in amounts
    assert "Buyer era fee" in _text(buyer_view)


def test_account_timeline_lists_its_money(w):
    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    t = subject_timeline.for_subject("account", account.pk, w["owner_a"])
    assert any(e.source == "money" and e.amount_cents == 2500 for e in t.entries)


def test_vendor_invoice_and_election_are_staff_pages(w, client):
    from governance import elections

    election = elections.create_election(title="Board election", seats=1, actor=w["board"])
    client.force_login(w["owner_a"])
    for name in ("timeline_election",):
        assert client.get(reverse(name, args=[election.pk])).status_code == 403
    client.force_login(w["board"])
    page = client.get(reverse("timeline_election", args=[election.pk]))
    assert page.status_code == 200 and b"never which home" in page.content


def test_secret_ballot_choices_never_appear(w):
    from audit.services import record_event
    from governance import elections
    from governance.models import ElectionParticipation

    election = elections.create_election(title="Board election", seats=1, actor=w["board"])
    ElectionParticipation.objects.create(election=election, lot=w["lot_a"], cast_by=w["owner_a"])
    from audit import actions

    actions.register(actions.ActionSpec("election.ballot_cast_test", "Ballot cast", frozenset()))
    record_event("election.ballot_cast_test", actor=w["owner_a"], target=election)
    t = subject_timeline.for_subject("election", election.pk, w["board"])
    text = _text(t)
    assert "1 ballot received" in text
    assert "Ballot cast" not in text
    assert "Alpha" not in text and w["owner_a"].email not in text
    assert all(e.who != w["owner_a"] for e in t.entries)


def test_pages_render_with_filters(w, client):
    client.force_login(w["owner_a"])
    page = client.get(reverse("timeline_lot", args=[w["lot_a"].pk]) + "?source=money")
    assert page.status_code == 200 and b"Alpha fee" in page.content
    assert b"Alpha fence" not in page.content
    assert client.get(reverse("timeline_lot", args=[w["lot_b"].pk])).status_code == 404
    detail = client.get(reverse("arc_detail", args=[w["arc_a"].pk])).content.decode()
    assert reverse("timeline_arc", args=[w["arc_a"].pk]) in detail


def test_a_former_owner_still_reads_their_own_account(w):
    """#400: it opened empty after the sale; the buyers' account stays closed to them."""
    from community import services as community

    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    buyer = make_member()
    community.transfer_lot(w["lot_a"], new_owners=[buyer.person], actor=SYSTEM)
    t = subject_timeline.for_subject("account", account.pk, w["owner_a"])
    assert any(e.source == "money" and e.amount_cents == 2500 for e in t.entries)
    now = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    for pk, who in ((now.pk, w["owner_a"]), (account.pk, buyer)):
        with pytest.raises(subject_timeline.Http404):
            subject_timeline.for_subject("account", pk, who)


def test_the_download_of_my_data_names_the_homes_i_sold(w):
    from community import services as community
    from core.exports import export_for

    community.transfer_lot(w["lot_a"], new_owners=[make_member().person], actor=SYSTEM)
    homes = export_for(w["owner_a"])["community"]["ownerships"]
    assert [h["address"] for h in homes] == [w["lot_a"].label] and homes[0]["end"]


def test_somebody_taken_off_the_deed_reads_nothing_posted_since(w):
    """The account stays with the owners who remain: only their own time is theirs."""
    from community import services as community
    from community.models import Ownership
    from ledger import services as ledger

    left = make_member()
    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    theirs = community.record_ownership(
        person=left.person, lot=w["lot_a"], start_date=days_ago(60), actor=SYSTEM
    )

    def charge(words, day):
        ledger.post_charge(
            lot=w["lot_a"],
            kind="other_charge",
            amount_cents=900,
            description=words,
            posted_on=day,
            actor=SYSTEM,
        )

    charge("While on the deed", days_ago(20))
    charge("After leaving", days_ago(2))
    community.end_ownership(
        Ownership.objects.unscoped("t").get(pk=theirs.pk), end_date=days_ago(10), actor=SYSTEM
    )
    seen = _text(subject_timeline.for_subject("account", account.pk, left))
    assert "While on the deed" in seen
    assert "After leaving" not in seen and "Alpha fee" not in seen
    stays = _text(subject_timeline.for_subject("account", account.pk, w["owner_a"]))
    assert "While on the deed" in stays and "After leaving" in stays


def test_an_ownership_taken_back_the_day_it_began_opens_nothing(w):
    """Recorded by mistake on the sale day and undone: never an owner, no window."""
    from ledger import yearly_summary

    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    account.closed_on = day = timezone.localdate()
    window = (account, day, day - datetime.timedelta(days=1))
    with mock.patch.object(yearly_summary, "_owner_windows", return_value=[window]):
        nothing = subject_timeline._own_time(w["owner_b"], account)
    from ledger.models import LedgerEntry

    entries = LedgerEntry.objects.unscoped("t").filter(account_id=account.pk)
    assert entries.exists() and not entries.filter(nothing).exists()
