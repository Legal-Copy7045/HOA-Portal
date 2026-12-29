"""A home's yearly summary (D202, owner 2026-12-10): one click, scoped to the
ownership era. A sale in the year splits it (each side sees its part, never
the other's), a back-dated transfer moves the buyer's entries to the buyer's
part, a former owner sees only their own time; the board, manager and auditor
see the whole year with the eras marked; another home's owner gets 404; the
auditor only reads; the PDF carries the letterhead and the year's figures;
the board sends the current owners' part through Send statement with the
statements' delivery rules; the page's queries do not grow with the year's
records. The date is frozen; all data is fictional."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from arc.models import ArcRequest, ArcState, Decision
from audit.models import AuditEvent
from community import services as community
from community.models import Account, Role
from community.tests.factories import LotFactory, make_member
from compliance.models import Violation
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents import services as documents
from documents.tests.helpers import pdf
from ledger import letters, statement_send
from ledger import services as ledger
from ledger import yearly_summary as ys
from ledger.models import StatementSend
from ledger.tests.test_statement_send import _letterhead, _profile

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 6, 15, 16, 0, tzinfo=datetime.UTC)
D = datetime.date
SALE = D(2026, 3, 1)


@pytest.fixture(autouse=True)
def frozen():
    with time_machine.travel(NOW, tick=False):
        yield


def _at(day: datetime.date) -> datetime.datetime:
    return datetime.datetime(day.year, day.month, day.day, 16, 0, tzinfo=datetime.UTC)


def _charge(lot, cents, text, on):
    return ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description=text,
        posted_on=on,
        actor=SYSTEM,
    )


def _arc(lot, person, title, submitted, decided=None, outcome=ArcState.APPROVED):
    with system_access("t"):
        r = ArcRequest.objects.create(
            lot=lot,
            applicant=person,
            title=title,
            description="Fictional request",
            state=outcome if decided else ArcState.IN_REVIEW,
            created_at=_at(submitted),
            submitted_at=_at(submitted),
            decided_at=_at(decided) if decided else None,
        )
        if decided:
            Decision.objects.create(
                request=r, outcome=outcome, decided_at=_at(decided), citation="ARC Guidelines §2"
            )
    return r


def _violation(lot, board, text, opened, closed=None):
    with system_access("t"):
        return Violation.objects.create(
            lot=lot,
            category="trash",
            description=text,
            reported_by=board,
            state="cured" if closed else "noticed",
            created_at=_at(opened),
            noticed_at=_at(opened),
            state_changed_at=_at(closed or opened),
        )


def _document(lot, board, title, day, goes=False):
    with time_machine.travel(_at(day), tick=False):
        doc = documents.create_document(
            title=title, category="other", visibility="lot", lot=lot, file=pdf(), actor=board
        )
    if goes:
        documents.set_transfers_with_lot(doc, value=True, actor=board)
    return doc


@pytest.fixture
def w():
    _letterhead()
    lot = LotFactory(street_address="14 Example Lane\nAnytown, PA 19380")
    other = LotFactory(street_address="16 Example Lane\nAnytown, PA 19380")
    board = make_member(board=True, email="board@example.test")
    seller = make_member(lots=[lot], since=D(2025, 3, 1), email="sam@example.test")
    neighbor = make_member(lots=[other], since=D(2024, 1, 1))
    _charge(lot, 1500, "Pool key", D(2025, 4, 1))
    ledger.record_payment(
        lot=lot, amount_cents=1000, received_on=D(2025, 12, 20), reference="101", actor=board
    )
    _charge(lot, 800, "Gate repair (Declaration §9.3)", D(2026, 2, 2))
    # Posted while the seller still held the home on record; the sale below is
    # recorded later with an earlier date, so it moves to the buyer's account.
    _charge(lot, 300, "Moved mulch charge", D(2026, 3, 10))
    _charge(other, 9900, "Neighbor charge", D(2026, 2, 3))
    seller_person = seller.person
    _arc(lot, seller_person, "Seller fence", D(2026, 2, 10), decided=D(2026, 2, 20))
    _violation(lot, board, "Seller trash cans", D(2026, 1, 15), closed=D(2026, 2, 1))
    _document(lot, board, "Seller approval letter", D(2026, 2, 5))
    _document(lot, board, "Boundary survey", D(2026, 1, 20), goes=True)
    buyer = make_member(email="bea@example.test")
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=SALE,  # back-dated: recorded today, June 15
            contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
            actor=SYSTEM,
        )
    # The buyer's own delivery choice, made once they own the home: email.
    _profile(buyer, electronic_notice_consent=True)
    _charge(lot, 4400, "Buyer patio charge", D(2026, 4, 1))
    _arc(lot, buyer.person, "Buyer shed", D(2026, 4, 10))
    _violation(lot, board, "Buyer parking", D(2026, 5, 1))
    _document(lot, board, "Buyer driveway note", D(2026, 5, 5))
    return {
        "lot": lot,
        "other": other,
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "seller": seller,
        "buyer": buyer,
        "neighbor": neighbor,
    }


def _texts(summary) -> str:
    out = []
    for era in summary.eras:
        out += [e.description for e in era.statement.entries]
    out += [a["title"] for a in summary.arc]
    out += [v["violation"].description for v in summary.violations]
    out += [d["title"] for d in summary.documents]
    return " | ".join(out)


# --- Era splits ---------------------------------------------------------------------------


def test_a_sale_mid_year_splits_the_year_between_seller_and_buyer(w):
    seller = ys.for_owner(w["seller"], w["lot"], 2026)
    buyer = ys.for_owner(w["buyer"], w["lot"], 2026)
    (s,) = seller.eras
    (b,) = buyer.eras
    assert (s.start, s.end) == (D(2026, 1, 1), D(2026, 2, 28))
    assert (b.start, b.end) == (SALE, D(2026, 6, 15))  # never after today
    assert s.account.pk != b.account.pk
    # The seller's part: the balance brought into the year and their charge.
    assert s.opening_balance == 500 and s.closing_balance == 1300
    assert [e.description for e in s.other_charges] == ["Gate repair (Declaration §9.3)"]
    seller_text, buyer_text = _texts(seller), _texts(buyer)
    for theirs in ("Gate repair", "Seller fence", "Seller trash cans"):
        assert theirs in seller_text and theirs not in buyer_text
    for theirs in ("Buyer patio charge", "Buyer shed", "Buyer parking", "Buyer driveway note"):
        assert theirs in buyer_text and theirs not in seller_text
    assert "Neighbor charge" not in seller_text + buyer_text


def test_a_back_dated_transfer_moves_the_buyers_entries_to_the_buyers_part(w):
    seller_text = _texts(ys.for_owner(w["seller"], w["lot"], 2026))
    (b,) = ys.for_owner(w["buyer"], w["lot"], 2026).eras
    assert "Moved mulch charge" not in seller_text
    assert "Moved mulch charge" in [e.description for e in b.other_charges]
    assert b.opening_balance == 0  # nothing of the seller's balance


def test_a_former_owner_sees_only_their_own_era_and_no_documents(w, client):
    client.force_login(w["seller"])
    page = client.get(reverse("my_yearly_summary", args=[w["lot"].pk]), {"year": 2026})
    assert page.status_code == 200
    body = page.content.decode()
    assert "Gate repair" in body and "Seller fence" in body
    assert "Trash and recycling" in body and "Parking and vehicles" not in body
    for not_theirs in ("Buyer patio", "Buyer shed", "Moved mulch", 'data-testid="era-sold"'):
        assert not_theirs not in body
    # A former owner with no home and no role reads no documents (D194).
    assert "Seller approval letter" not in body and "Boundary survey" not in body
    # The year before: their own time from their start.
    (era,) = ys.for_owner(w["seller"], w["lot"], 2025).eras
    assert era.start == D(2025, 3, 1) and era.closing_balance == 500
    # A year after their sale has nothing of theirs.
    assert ys.for_owner(w["seller"], w["lot"], 2027).empty


def test_the_buyer_sees_documents_of_their_time_and_those_going_with_the_home(w):
    docs = {d["title"] for d in ys.for_owner(w["buyer"], w["lot"], 2026).documents}
    assert docs == {"Buyer driveway note", "Boundary survey"}
    assert ys.for_owner(w["buyer"], w["lot"], 2025).empty  # before their time


def test_the_board_sees_the_whole_year_with_the_eras_marked(w, client):
    summary = ys.for_board(w["board"], w["lot"], 2026)
    seller, buyer = summary.eras
    assert seller.ends_in_year and seller.closed_on == SALE and not seller.starts_in_year
    assert buyer.starts_in_year and buyer.opened_on == SALE
    assert seller.owners and buyer.owners and seller.owners != buyer.owners
    text = _texts(summary)
    for every in ("Gate repair", "Buyer patio", "Seller fence", "Buyer shed", "Seller approval"):
        assert every in text
    client.force_login(w["board"])
    body = client.get(reverse("lot_yearly_summary", args=[w["lot"].pk]), {"year": 2026})
    body = body.content.decode()
    assert 'data-testid="era-sold"' in body and 'data-testid="era-bought"' in body
    assert 'data-testid="yearly-summary-send"' in body


# --- Access -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["my_yearly_summary", "my_yearly_summary_pdf"])
def test_another_homes_owner_gets_not_found(w, client, name):
    client.force_login(w["neighbor"])
    assert client.get(reverse(name, args=[w["lot"].pk]), {"year": 2026}).status_code == 404
    # The buyer never reaches the neighbor's home either.
    client.force_login(w["buyer"])
    assert client.get(reverse(name, args=[w["other"].pk]), {"year": 2026}).status_code == 404


@pytest.mark.parametrize("name", ["lot_yearly_summary", "lot_yearly_summary_pdf"])
def test_owners_cannot_open_the_boards_summary(w, client, name):
    for who in ("buyer", "seller", "neighbor"):
        client.force_login(w[who])
        assert client.get(reverse(name, args=[w["lot"].pk])).status_code == 403


@pytest.mark.parametrize(
    ("who", "name"),
    [
        ("seller", "my_yearly_summary"),
        ("seller", "my_yearly_summary_pdf"),
        ("buyer", "my_yearly_summary"),
        ("board", "lot_yearly_summary"),
        ("board", "lot_yearly_summary_pdf"),
    ],
)
def test_the_summary_pages_are_read_only_a_post_is_405(w, client, who, name):
    # 0.91.0 integration: the simulation's former-owner sweep found POST answered 200.
    client.force_login(w[who])
    url = reverse(name, args=[w["lot"].pk])
    assert client.get(url, {"year": 2026}).status_code == 200
    assert client.post(url, {"year": 2026}).status_code == 405


def test_the_auditor_reads_the_whole_year_and_cannot_send(w, client):
    client.force_login(w["auditor"])
    page = client.get(reverse("lot_yearly_summary", args=[w["lot"].pk]), {"year": 2026})
    assert page.status_code == 200
    body = page.content.decode()
    assert "Gate repair" in body and "Buyer patio" in body
    assert 'data-testid="yearly-summary-send"' not in body
    assert client.get(reverse("lot_statement_send", args=[w["lot"].pk])).status_code == 403
    assert (
        client.post(
            reverse("lot_statement_send", args=[w["lot"].pk]),
            {"channel": "email", "period": "s2026"},
        ).status_code
        == 403
    )
    assert not mail.outbox


def test_the_year_defaults_to_last_year_and_a_bad_year_goes_back(w, client):
    client.force_login(w["buyer"])
    url = reverse("my_yearly_summary", args=[w["lot"].pk])
    # Their only year is this one (bought in 2026): the default falls back to it.
    assert client.get(url).context["summary"].year == 2026
    reply = client.get(url, {"year": "1999"})
    assert reply.status_code == 302 and reply["Location"] == reverse("my_account")
    client.force_login(w["board"])
    page = client.get(reverse("lot_yearly_summary", args=[w["lot"].pk]))
    assert page.context["summary"].year == 2025


def test_the_pickers_are_on_my_account_my_history_and_the_homes_page(w, client):
    client.force_login(w["buyer"])
    body = client.get(reverse("my_account")).content.decode()
    assert reverse("my_yearly_summary", args=[w["lot"].pk]) in body
    client.force_login(w["seller"])
    body = client.get(reverse("my_history")).content.decode()
    assert reverse("my_yearly_summary", args=[w["lot"].pk]) in body
    client.force_login(w["board"])
    body = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="yearly-summary-card"' in body
    assert reverse("lot_yearly_summary", args=[w["lot"].pk]) in body


# --- The PDF ------------------------------------------------------------------------------


def test_the_owners_pdf_has_the_letterhead_and_only_their_part(w, client):
    client.force_login(w["buyer"])
    response = client.get(reverse("my_yearly_summary_pdf", args=[w["lot"].pk]), {"year": 2026})
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    text = pdf_text(response.content)
    assert "Yearly summary for 2026" in text and "Example Farms HOA" in text
    assert "Buyer patio charge" in text and "Moved mulch charge" in text
    assert "Buyer shed" in text and "Boundary survey" in text
    assert "Gate repair" not in text and "Seller fence" not in text
    assert "Your time as owner: Mar 1, 2026 to Jun 15, 2026" in text
    event = AuditEvent.objects.filter(action="ledger.yearly_summary_downloaded").latest("pk")
    assert event.metadata == {"lot_id": w["lot"].pk, "year": 2026, "board": False}


def test_the_boards_pdf_marks_each_account_and_the_citations(w):
    text = pdf_text(letters.yearly_summary_pdf(ys.for_board(w["board"], w["lot"], 2026)))
    assert "sold Mar 1, 2026" in text and "bought Mar 1, 2026" in text
    assert "Gate repair (Declaration §9.3)" in text
    assert "Decision: Approved (ARC Guidelines §2)" in text
    assert "Balance on Jan 1, 2026" in text


# --- Sending (the board's side) ------------------------------------------------------------


def test_the_board_sends_the_current_owners_part_by_their_chosen_way(w, client):
    client.force_login(w["board"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    page = client.get(url, {"period": "s2026", "channel": "chosen"}).content.decode()
    assert 'value="s2026" selected' in page and "Yearly summary for 2026" in page
    assert not mail.outbox  # nothing goes by looking
    reply = client.post(url, {"channel": "chosen", "period": "s2026"}, follow=True)
    notes = [str(m) for m in reply.context["messages"]]
    assert notes and notes[0].startswith("Statement sent"), notes
    (message,) = mail.outbox
    assert message.to == ["bea@example.test"] and "yearly summary for 2026" in message.subject
    name, data, _kind = message.attachments[0]
    assert name == "yearly-summary-2026.pdf"
    text = pdf_text(data)
    assert "Buyer patio charge" in text and "Gate repair" not in text
    assert "Seller fence" not in text and "Seller approval letter" not in text
    with system_access("t"):
        assert StatementSend.objects.get().period == "s2026"
    (row,) = statement_send.history(w["lot"].pk)
    assert row["text"].startswith("Yearly summary for 2026 sent")


def test_a_year_before_the_current_owners_is_refused_and_mail_carries_the_summary(w):
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    with pytest.raises(statement_send.StatementSendError):
        statement_send.read_period(account, "s2025")
    spec = statement_send.enclosure_spec(account, "s2026", D(2026, 6, 15))
    paras, _margin = statement_send.enclosure_paragraphs(spec)
    text = " ".join(str(p[1]) for p in paras)
    assert "Yearly summary for 2026" in text and "Buyer patio charge" in text
    assert "Gate repair" not in text


def test_a_sellers_record_finished_after_the_sale_is_absent_from_the_buyers_sent_summary(w):
    """C-1 (0.91.0 review): the sent summary is scoped as the buyer's own
    pages are; a seller's ARC request decided and a violation closed after the
    sale stay out: the same as the buyer's own summary."""
    seller = w["seller"].person
    _arc(lot := w["lot"], seller, "Seller late deck", D(2026, 2, 12), decided=D(2026, 4, 2))
    _violation(lot, w["board"], "Seller late weeds", D(2026, 2, 3), closed=D(2026, 4, 3))
    _violation(lot, w["board"], "Seller unresolved mailbox", D(2026, 2, 4))
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    text = _texts(ys.current_era(lot, account, 2026))
    assert "Seller late deck" not in text and "Seller late weeds" not in text
    assert "Buyer shed" in text and "Buyer parking" in text
    # Exactly what the buyer's own summary shows them.
    assert text == _texts(ys.for_owner(w["buyer"], lot, 2026))
    assert "Boundary survey" in text and "Seller approval letter" not in text
    spec = statement_send.enclosure_spec(account, "s2026", D(2026, 6, 15))
    paras, _margin = statement_send.enclosure_paragraphs(spec)
    sent = " ".join(str(p[1]) for p in paras)
    assert "Seller late deck" not in sent and "Seller late weeds" not in sent


def test_closed_is_the_first_cure_dismissal_or_upholding_and_owners_count_from_notice(w):
    """B-4 (0.91.0 review): "closed" is the first day the case ended (from its
    history), not a later close; an owner's "opened" is the day the notice
    went, as their own pages show it."""
    from core.models import WorkflowEvent

    lot, board = w["lot"], w["board"]
    with system_access("t"):
        v = Violation.objects.create(
            lot=lot,
            category="trash",
            description="Board-side cured then closed",
            reported_by=board,
            state="closed",
            created_at=_at(D(2025, 12, 1)),
            noticed_at=_at(D(2025, 12, 5)),
            state_changed_at=_at(D(2026, 6, 1)),
        )
        WorkflowEvent.objects.create(
            workflow="violation",
            object_id=str(v.pk),
            action="mark_cured",
            from_state="noticed",
            to_state="cured",
            created_at=_at(D(2026, 1, 10)),
        )
        late = Violation.objects.create(
            lot=lot,
            category="trash",
            description="Reported before the sale, noticed after",
            reported_by=board,
            state="noticed",
            created_at=_at(D(2026, 2, 25)),
            noticed_at=_at(D(2026, 3, 5)),
            state_changed_at=_at(D(2026, 3, 5)),
        )
    rows = {r["violation"].pk: r for r in ys.for_board(board, lot, 2026).violations}
    assert rows[v.pk]["closed"] == D(2026, 1, 10)
    mine = {r["violation"].pk: r for r in ys.for_owner(w["buyer"], lot, 2026).violations}
    assert mine[late.pk]["opened"] == D(2026, 3, 5)


def test_a_sale_recorded_later_keeps_the_sale_days_documents_and_what_was_noticed_since(w):
    """#527: documents go by the day alone, as the buyer's Documents page does;
    a violation by the day it was noticed, not the day it was reported."""
    from core.policy import sale_day_split

    lot, board = w["lot"], w["board"]
    _document(lot, board, "Sale day survey", SALE)
    v = _violation(lot, board, "Reported before, noticed after", D(2026, 2, 25), D(2026, 4, 9))
    with system_access("t"):
        assert sale_day_split(lot.pk, SALE) is not None
        Violation.objects.filter(pk=v.pk).update(noticed_at=_at(D(2026, 3, 20)))
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    text = _texts(ys.current_era(lot, account, 2026))
    assert "Sale day survey" in text and "Reported before, noticed after" in text
    assert text == _texts(ys.for_owner(w["buyer"], lot, 2026))


def test_the_bought_mark_on_jan_1_and_never_on_the_first_account():
    """B-7 (0.91.0 review)."""
    jan1 = ys.Era(None, D(2026, 1, 1), D(2026, 6, 15), D(2026, 1, 1), None)
    assert jan1.starts_in_year
    first = ys.Era(None, D(2026, 3, 1), D(2026, 6, 15), D(2026, 3, 1), None, first=True)
    assert not first.starts_in_year


# --- Query budget -------------------------------------------------------------------------


def _count(client, url) -> int:
    from core.tests.test_query_budget import _fixed_start

    _fixed_start()
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(url, {"year": 2026}).status_code == 200
    return len(ctx.captured_queries)


@pytest.mark.parametrize(
    "who,name", [("board", "lot_yearly_summary"), ("buyer", "my_yearly_summary")]
)
def test_the_page_does_not_grow_with_the_years_records(w, client, who, name):
    client.force_login(w[who])
    url = reverse(name, args=[w["lot"].pk])
    client.get(url, {"year": 2026})  # warm the per-process copies
    before = _count(client, url)
    for n in range(4):
        _charge(w["lot"], 100 + n, f"Extra charge {n}", D(2026, 4, 2 + n))
        _arc(w["lot"], w["buyer"].person, f"Extra request {n}", D(2026, 4, 2 + n))
        _violation(w["lot"], w["board"], f"Extra violation {n}", D(2026, 4, 2 + n))
        _document(w["lot"], w["board"], f"Extra document {n}", D(2026, 4, 2 + n))
    after = _count(client, url)
    assert after == before
    assert after <= {"board": 230, "buyer": 120}[who]


def test_the_sale_days_own_requests_stay_with_whoever_made_them(w):
    """The sent summary splits the sale day at the moment the transfer was recorded, as
    the buyer's own pages do."""
    lot, buyer = w["other"], make_member(email="cy@example.test")
    today = D(2026, 6, 15)
    with time_machine.travel(NOW - datetime.timedelta(hours=1), tick=False):
        _arc(lot, w["neighbor"].person, "Seller porch", today)
    _arc_at = ArcRequest.objects.unscoped("t").get(title="Seller porch").created_at
    with (
        time_machine.travel(NOW + datetime.timedelta(hours=1), tick=False),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=today,
            contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
            actor=SYSTEM,
        )
        with system_access("t"):
            account = Account.objects.get(lot=lot, closed_on__isnull=True)
        assert _arc_at.date() == account.opened_on
        assert "Seller porch" not in _texts(ys.current_era(lot, account, 2026))


def test_a_home_sold_twice_in_one_day_sends_the_last_buyer_only_their_own_hours(w):
    """0.177.1 SEC-002, SIR-506: the middle owner's request was in the last buyer's summary."""
    lot, today = w["other"], D(2026, 6, 15)
    middle, last = make_member(email="mid@example.test"), make_member(email="last@example.test")
    for hours, buyer, title in ((1, middle, "Middle porch"), (3, last, "Last porch")):
        with (
            time_machine.travel(NOW + datetime.timedelta(hours=hours), tick=False),
            mock.patch("community.tasks.notify_board.defer"),
        ):
            community.transfer_lot(
                lot,
                new_owners=[buyer.person],
                transfer_date=today,
                contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
                actor=SYSTEM,
            )
        with time_machine.travel(NOW + datetime.timedelta(hours=hours + 1), tick=False):
            _arc(lot, buyer.person, title, today)
            # After this sale and before the next one, not at the helper's fixed hour (#597).
            ArcRequest.objects.unscoped("t").filter(title=title).update(created_at=timezone.now())
    with time_machine.travel(NOW + datetime.timedelta(hours=5), tick=False):
        with system_access("t"):
            account = Account.objects.get(lot=lot, closed_on__isnull=True)
        shown = _texts(ys.current_era(lot, account, 2026))
    assert "Last porch" in shown and "Middle porch" not in shown
