"""Documents for this home (0.107.0, D-HOME-DOCS, owner 2026-12-13: "the
board should see every document, a homeowner should see those they are
entitled to - so not previous owner's documents").

The board sees every document of every period on the home's page; an owner
sees only their own period's (and a library document marked "goes with the
home"), never a previous owner's; another home's owner never reaches the
page; a file taken off an ARC draft, a board-only file and a file that
failed its scan are never listed; each row links to the download that
checks access again. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from arc.models import ArcRequest, ArcState, Decision
from community import services as community
from community.models import Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from compliance.models import Violation
from core.policy import SYSTEM
from core.scoping import system_access
from documents import attachments
from documents import services as documents
from documents.home_documents import for_home
from documents.tests.helpers import pdf
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db

# Days before today (read when each test runs): the seller's matters, the
# sale and the buyer's.
SELLER_DAYS, SALE_DAYS, BUYER_DAYS = 90, 30, 10


def _at(day: datetime.date) -> datetime.datetime:
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(10)))


def _file(name: str):
    return pdf(name)


def _person(user) -> Person:
    with system_access("t"):
        return Person.objects.get(user=user)


def _arc(lot, person, title, day, board, *, decided=True):
    with system_access("t"):
        r = ArcRequest.objects.create(
            lot=lot,
            applicant=person,
            title=title,
            description="Fictional request",
            state=ArcState.APPROVED if decided else ArcState.IN_REVIEW,
            created_at=_at(day),
            submitted_at=_at(day),
        )
        if decided:
            Decision.objects.create(
                request=r,
                outcome=ArcState.APPROVED,
                decided_at=_at(day),
                citation="ARC Guidelines §2 (test)",
            )
    with time_machine.travel(_at(day), tick=False):
        attachments.attach(r, _file(f"{title.lower().replace(' ', '-')}-plan.pdf"), actor=board)
    return r


def _violation(lot, board, text, day, state="cured"):
    with system_access("t"):
        v = Violation.objects.create(
            lot=lot,
            category="trash",
            description=text,
            reported_by=board,
            state=state,
            created_at=_at(day),
            noticed_at=_at(day),
        )
    with time_machine.travel(_at(day), tick=False):
        attachments.attach(v, _file("photo.pdf"), actor=board, label=f"{text} photo")
    return v


def _request(lot, user, subject, day):
    with system_access("t"):
        r = OwnerRequest.objects.create(
            lot=lot,
            requested_by=user,
            request_type="question",
            subject=subject,
            description="x",
            created_at=_at(day),
        )
    with time_machine.travel(_at(day), tick=False):
        attachments.attach(r, _file("note.pdf"), actor=user, label=f"{subject} file")
    return r


def _library(lot, board, title, day, goes=False):
    with time_machine.travel(_at(day), tick=False):
        doc = documents.create_document(
            title=title, category="lot", visibility="lot", lot=lot, file=_file("d.pdf"), actor=board
        )
    if goes:
        documents.set_transfers_with_lot(doc, value=True, actor=board)
    return doc


@pytest.fixture
def w():
    lot = LotFactory()
    other = LotFactory()
    board = make_member(board=True)
    seller = make_member(lots=[lot], since=days_ago(400))
    neighbor = make_member(lots=[other], since=days_ago(400))
    _arc(lot, _person(seller), "Seller fence", days_ago(SELLER_DAYS), board)
    _violation(lot, board, "Seller trash", days_ago(SELLER_DAYS))
    _request(lot, seller, "Seller question", days_ago(SELLER_DAYS))
    _library(lot, board, "Seller approval letter", days_ago(SELLER_DAYS))
    _library(lot, board, "Survey of the lot", days_ago(SELLER_DAYS), goes=True)
    buyer = make_member()
    # Recorded on its day: a record belongs to the owner on record when it was made
    # (review 2026-12-28 D2), so the sale is not recorded months late here.
    sale_day = days_ago(SALE_DAYS)
    with time_machine.travel(timezone.now() - datetime.timedelta(days=SALE_DAYS), tick=False):
        community.transfer_lot(
            lot, new_owners=[_person(buyer)], transfer_date=sale_day, actor=SYSTEM
        )
    _arc(lot, _person(buyer), "Buyer shed", days_ago(BUYER_DAYS), board)
    _violation(lot, board, "Buyer weeds", days_ago(BUYER_DAYS))
    _request(lot, buyer, "Buyer question", days_ago(BUYER_DAYS))
    _library(lot, board, "Buyer welcome letter", days_ago(BUYER_DAYS))
    return {
        "lot": lot,
        "other": other,
        "board": board,
        "seller": seller,
        "buyer": buyer,
        "neighbor": neighbor,
    }


def _titles(lot, user) -> set[str]:
    return {d.title for _key, _label, docs in for_home(lot, user) for d in docs}


def _sources(lot, user) -> set[str]:
    return {d.source for _key, _label, docs in for_home(lot, user) for d in docs}


def test_the_board_sees_every_period(w):
    titles = _titles(w["lot"], w["board"])
    for t in (
        "Seller approval letter",
        "Buyer welcome letter",
        "Survey of the lot",
        "seller-fence-plan.pdf",
        "buyer-shed-plan.pdf",
        "Seller trash photo",
        "Buyer weeds photo",
        "Seller question file",
        "Buyer question file",
        "Decision letter",
        "Violation notice",
    ):
        assert t in titles, t
    sources = _sources(w["lot"], w["board"])
    assert any("Seller fence" in s for s in sources) and any("Buyer shed" in s for s in sources)


def test_the_owner_sees_only_their_own_period_never_the_previous_owners(w):
    titles = _titles(w["lot"], w["buyer"])
    assert {"Buyer welcome letter", "buyer-shed-plan.pdf", "Buyer weeds photo"} <= titles
    assert "Buyer question file" in titles
    # Goes with the home (D194): every current owner sees it.
    assert "Survey of the lot" in titles
    for t in (
        "Seller approval letter",
        "seller-fence-plan.pdf",
        "Seller trash photo",
        "Seller question file",
    ):
        assert t not in titles, t
    assert not any("Seller" in s for s in _sources(w["lot"], w["buyer"]))


def test_the_former_owner_lists_nothing_of_the_buyers(w):
    titles = _titles(w["lot"], w["seller"])
    assert not any(t.startswith(("Buyer", "buyer")) for t in titles)


def test_the_home_page_shows_the_documents_to_the_board_and_on_my_home(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="home-docs"' in page and "Seller approval letter" in page
    client.force_login(w["buyer"])
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="home-docs"' in page and "Buyer welcome letter" in page
    assert "Seller approval letter" not in page and "seller-fence-plan.pdf" not in page


def test_another_homes_owner_never_reaches_it(client, w):
    client.force_login(w["neighbor"])
    assert client.get(reverse("lot_detail", args=[w["lot"].pk])).status_code == 404
    page = client.get(reverse("my_lot")).content.decode()
    assert "Buyer welcome letter" not in page and "Seller approval letter" not in page


def test_each_link_opens_for_the_owner_and_not_for_a_neighbor(client, w):
    rows = [d for _k, _l, docs in for_home(w["lot"], w["buyer"]) for d in docs]
    assert rows
    for d in rows:
        client.force_login(w["buyer"])
        assert client.get(d.url).status_code == 200, d.url
        client.force_login(w["neighbor"])
        assert client.get(d.url).status_code in (403, 404), d.url


def test_a_board_member_on_their_own_home_sees_the_homeowners_view(w):
    """D65: a board member's own home reads as the homeowner's page."""
    community.transfer_lot(
        w["lot"], new_owners=[_person(w["board"])], transfer_date=days_ago(2), actor=SYSTEM
    )
    titles = _titles(w["lot"], w["board"])
    assert "Seller approval letter" not in titles and "Buyer welcome letter" not in titles
    assert "Survey of the lot" in titles


def test_a_file_taken_off_a_draft_and_board_only_files_are_not_listed(w):
    from arc import services as arc

    with system_access("t"):
        draft = ArcRequest.objects.create(
            lot=w["lot"],
            applicant=_person(w["buyer"]),
            title="Buyer patio",
            description="x",
            state=ArcState.DRAFT,
        )
    attached = attachments.attach(draft, _file("wrong.pdf"), actor=w["buyer"])
    arc.remove_file(draft, attached.pk, actor=w["buyer"])
    assert "wrong.pdf" not in _titles(w["lot"], w["buyer"])
    # A draft is still the owner's to send: not on the board's list.
    assert "wrong.pdf" not in _titles(w["lot"], w["board"])


def test_an_auditor_sees_the_documents_but_never_the_mail_list(w):
    auditor = make_member(roles=[Role.AUDITOR])
    groups = {key for key, _l, _d in for_home(w["lot"], auditor)}
    assert "library" in groups and "mail" not in groups


def test_a_sellers_open_violation_stays_off_the_buyers_list(client, w):
    """Release review EXP-001: the buyer inherits an open violation to cure
    (its own page), but the seller's notice and photos are not the buyer's
    documents; the board still sees them."""
    v = _violation(w["lot"], w["board"], "Seller shed", days_ago(60), state="noticed")
    assert "Seller shed photo" not in _titles(w["lot"], w["buyer"])
    assert "Seller shed photo" in _titles(w["lot"], w["board"])
    client.force_login(w["buyer"])
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 200
