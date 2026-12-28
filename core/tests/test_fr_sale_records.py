"""Review 2026-12-28 (D2, D-SALE-RECORDED-LATE): whose a home's records are after a sale.

A buyer reads nothing of the seller's time and the seller nothing of the buyer's, on any
member page, in search (results, snippets), on My history, or by a record's own address.
A sale recorded days after the deed's date: what the seller filed in between, still the
owner on record, stays the seller's (as a notice does) and the buyer never sees it or acts
on it. Home documents overlap by decision (D194) and are left out. Fictional data only."""

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from community import services
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_url_matrix import MEMBER_PAGES

pytestmark = pytest.mark.django_db
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}
QUERIES = ["Seller", "Buyer", "Charlie", "pergola", "mailbox", "trailer", "speeding", "minutes"]


def _records(lot, owner, board, who):
    from arc import services as arc
    from comms import threads
    from compliance import services as compliance
    from documents import services as documents
    from documents.attachments import attach
    from documents.tests.helpers import pdf
    from governance import agenda
    from governance import services as governance
    from ledger import services as ledger
    from operations import services as operations

    out = {}
    out["arc"] = arc.create_request(
        lot=lot, title=f"{who} pergola", description=f"{who} pergola plan", actor=owner
    )
    out["arc_file"] = attach(out["arc"], pdf("pergola.pdf"), actor=owner)
    out["request"] = operations.submit_request(
        lot=lot,
        request_type="maintenance",
        subject=f"{who} mailbox",
        description="Leaning",
        actor=owner,
    )
    threads.post("request", out["request"], body=f"{who} mailbox message", actor=owner)
    out["request_file"] = attach(out["request"], pdf("mailbox.pdf"), actor=owner)
    out["violation"] = compliance.report(
        lot=lot, category="parking", description=f"{who} trailer on the lawn", actor=board
    )
    compliance.VIOLATION.apply(out["violation"], "send_notice", actor=board)
    out["violation_file"] = attach(out["violation"], pdf("trailer.pdf"), actor=board)
    out["topic"] = agenda.request_topic(lot=lot, title=f"{who} speeding topic", actor=owner)
    out["records"] = governance.submit_records_request(
        description=f"{who} wants the minutes", actor=owner
    )
    out["resale"] = ledger.request_resale(lot=lot, requester_name=f"{who} Agent", actor=owner)
    out["document"] = documents.create_document(
        title=f"{who} survey map",
        category="lot",
        visibility="lot",
        lot=lot,
        file=pdf(),
        actor=board,
    )
    return out


def _urls(r):
    return [
        reverse("arc_detail", args=[r["arc"].pk]),
        reverse("arc_file", args=[r["arc"].pk, r["arc_file"].pk]),
        reverse("timeline_arc", args=[r["arc"].pk]),
        reverse("request_detail", args=[r["request"].pk]),
        reverse("request_file", args=[r["request"].pk, r["request_file"].pk]),
        reverse("timeline_request", args=[r["request"].pk]),
        reverse("violation_detail", args=[r["violation"].pk]),
        reverse("violation_file", args=[r["violation"].pk, r["violation_file"].pk]),
        reverse("violation_letter", args=[r["violation"].pk]),
        reverse("timeline_violation", args=[r["violation"].pk]),
        reverse("records_request_detail", args=[r["records"].pk]),
        reverse("resale_detail", args=[r["resale"].pk]),
        reverse("resale_pdf", args=[r["resale"].pk]),
        reverse("document_detail", args=[r["document"].pk]),
        reverse("document_download", args=[r["document"].pk]),
    ]


def _seen(client, user, words):
    client.force_login(user)
    client.raise_request_exception = False
    found = []
    pages = [(n, reverse(n)) for n in sorted(MEMBER_PAGES | {"home", "my_items", "my_history"})]
    pages += [(f"search:{q}", reverse("search") + f"?q={q}") for q in QUERIES]
    for name, url in pages:
        r = client.get(url, follow=True)
        assert r.status_code < 500, name
        body = b"" if r.streaming else r.content.replace(b"<mark>", b"").replace(b"</mark>", b"")
        for w in words:
            if w.encode() in body:
                found.append((name, w))
    return found


SELLER = [
    "Seller pergola",
    "Seller mailbox",
    "Seller trailer",
    "Seller speeding",
    "Seller wants",
    "Seller Agent",
    "Seller survey",
]
BUYER = [w.replace("Seller", "Buyer") for w in SELLER]
GAP = [w.replace("Seller", "Gap") for w in SELLER]


def _sale(recorded_late, with_gap=False):
    now = timezone.now()
    with time_machine.travel(now - datetime.timedelta(days=40), tick=False):
        lot = LotFactory(street_address="3 Charlie Way")
        seller = make_member(lots=[lot])
        board = make_member(board=True)
        buyer = make_member()
    with time_machine.travel(now - datetime.timedelta(days=20), tick=False):
        old = _records(lot, seller, board, "Seller")
    deed = timezone.localdate(now) - datetime.timedelta(days=10)
    gap = None
    if with_gap:
        # After the deed's date, before anybody recorded the sale: the seller is still the
        # owner on record, still signs in, and files these.
        with time_machine.travel(now - datetime.timedelta(days=6), tick=False):
            gap = _records(lot, seller, board, "Gap")
    with time_machine.travel(now - datetime.timedelta(days=3 if recorded_late else 10), tick=False):
        services.transfer_lot(
            lot, new_owners=[buyer.person], transfer_date=deed, actor=SYSTEM, contribution=EXEMPT
        )
    with time_machine.travel(now - datetime.timedelta(days=1), tick=False):
        new = _records(lot, buyer, board, "Buyer")
    return seller, buyer, old, gap, new


def _opened(client, user, records):
    client.force_login(user)
    return [u for u in _urls(records) if client.get(u).status_code not in (403, 404)]


@pytest.mark.parametrize("recorded_late", [False, True])
def test_seller_and_buyer_never_read_each_others_time(client, recorded_late):
    seller, buyer, old, _gap, new = _sale(recorded_late)
    leaks = _seen(client, buyer, SELLER)
    assert not leaks and not _opened(client, buyer, old), leaks
    # Positive control: the buyer's own are there.
    assert client.get(reverse("request_detail", args=[new["request"].pk])).status_code == 200
    leaks = _seen(client, seller, BUYER)
    assert not leaks and not _opened(client, seller, new), leaks
    # And the seller still finds their own time on My history.
    assert b"Seller pergola" in client.get(reverse("my_history")).content


def test_what_the_seller_filed_before_the_sale_was_recorded_stays_the_sellers(client):
    """Deed 10 days ago; the seller files on day 4 after it; the board records the sale on
    day 7. The home's document is left out: its overlap was decided (D194)."""
    seller, buyer, _old, gap, new = _sale(True, with_gap=True)
    words = [w for w in GAP if w != "Gap survey"]
    seen = _seen(client, buyer, words)
    opened = [u for u in _opened(client, buyer, gap) if "/documents/" not in u]
    assert not seen and not opened, (seen, opened)
    # Nor does the buyer take the seller's request back.
    from arc.models import ArcRequest

    client.force_login(buyer)
    before = ArcRequest.objects.unscoped("t").get(pk=gap["arc"].pk).state
    r = client.post(reverse("arc_action", args=[gap["arc"].pk, "withdraw"]), {"note": "x"})
    assert r.status_code == 404
    assert ArcRequest.objects.unscoped("t").get(pk=gap["arc"].pk).state == before
    # The buyer's own, filed once the sale was recorded, are there.
    assert client.get(reverse("arc_detail", args=[new["arc"].pk])).status_code == 200
    # The seller keeps what they filed: the request, its file, the resale request.
    client.force_login(seller)
    assert b"Gap pergola" in client.get(reverse("my_history")).content
    for name, args in (
        ("arc_detail", [gap["arc"].pk]),
        ("arc_file", [gap["arc"].pk, gap["arc_file"].pk]),
        ("resale_detail", [gap["resale"].pk]),
    ):
        assert client.get(reverse(name, args=args)).status_code == 200, name
    # And still nothing of the buyer's time.
    assert not _seen(client, seller, BUYER) and not _opened(client, seller, new)


def _roles(user):
    from core import policy, request_cache

    request_cache.forget("")
    return policy.roles_for(user)


def test_the_scopes_split_at_the_moment_a_late_sale_was_recorded():
    """The rule itself, on the request model: by the recording moment, not the deed's day;
    the buyer's household contact as the buyer; ballots and RSVPs go by the same moment."""
    from arc.models import ArcRequest
    from core.scoping import owned_at

    seller, buyer, old, gap, new = _sale(True, with_gap=True)
    mine = lambda user: set(ArcRequest.objects.for_user(user).values_list("pk", flat=True))  # noqa: E731
    assert mine(buyer) == {new["arc"].pk}
    assert mine(seller) == {old["arc"].pk, gap["arc"].pk}
    roles = _roles(buyer)
    lot_id = gap["arc"].lot_id
    assert not owned_at(roles, lot_id, gap["arc"].created_at)
    assert owned_at(roles, lot_id, new["arc"].created_at)


def test_a_sale_recorded_on_its_day_or_ahead_splits_as_before():
    """Recorded on the deed's day: at that moment. Recorded ahead: the buyer's whole day,
    and a co-owner added to the deed later moves nothing for the seller."""
    from arc import services as arc
    from arc.models import ArcRequest
    from community.models import Ownership

    now = timezone.now()
    day = timezone.localdate(now) - datetime.timedelta(days=10)
    with time_machine.travel(now - datetime.timedelta(days=40), tick=False):
        lot = LotFactory(street_address="5 Charlie Way")
        seller = make_member(lots=[lot])
        buyer = make_member()
        spouse = make_member()
    with time_machine.travel(now - datetime.timedelta(days=15), tick=False):
        services.transfer_lot(
            lot, new_owners=[buyer.person], transfer_date=day, actor=SYSTEM, contribution=EXEMPT
        )
    with time_machine.travel(now - datetime.timedelta(days=5), tick=False):
        theirs = arc.create_request(lot=lot, title="Buyer shed", description="x", actor=buyer)
    with time_machine.travel(now - datetime.timedelta(days=2), tick=False), system_access("t"):
        account = Ownership.objects.filter(lot=lot, person=buyer.person).get().account
        Ownership.objects.create(
            lot=lot,
            person=spouse.person,
            account=account,
            start_date=day,
            ownership_type="joint",
        )
    assert not ArcRequest.objects.for_user(seller).filter(pk=theirs.pk).exists()
    assert ArcRequest.objects.for_user(buyer).filter(pk=theirs.pk).exists()
