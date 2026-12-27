"""A home sold while a violation notice is open (review 12-25, #706).

The notice was the seller's, with the seller's date. At the sale it goes back
to "Reported" with no date and the board is told; the buyer sees nothing until
the board sends a notice of their own. The seller keeps the notice as it stood
when they left: no later steps, files or outcome.
"""

from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Ownership, Role
from community.tests.factories import LotFactory, make_member
from compliance import services
from compliance.models import Violation, ViolationState
from core.models import WorkflowEvent
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.workflow import WorkflowError
from documents.attachments import attachments_for

pytestmark = pytest.mark.django_db
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}


def png(name="fixed.png"):
    return SimpleUploadedFile(name, b"\x89PNG\r\n\x1a\nnot really a png", content_type="image/png")


@pytest.fixture
def w():
    lot = LotFactory(street_address="12 Fictional Court")
    board = make_member(board=True)
    community.set_rule(key="violation.cure_days", value="14", citation="Rules §2", actor=board)
    seller = make_member(lots=[lot])
    v = services.report(lot=lot, category="parking", description="Boat in driveway", actor=board)
    v = services.VIOLATION.apply(v, "send_notice", actor=board)
    return {
        "lot": lot,
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "seller": seller,
        "buyer": make_member(),
        "v": v,
    }


def _sell(w):
    return community.transfer_lot(
        w["lot"], new_owners=[w["buyer"].person], actor=w["board"], contribution=EXEMPT
    )


def _fresh(v):
    with system_access("test"):
        return Violation.objects.get(pk=v.pk)


def test_the_sale_puts_the_notice_back_to_reported_and_tells_the_board(
    w, django_capture_on_commit_callbacks
):
    assert w["v"].cure_by is not None
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _sell(w)
    v = _fresh(w["v"])
    assert (v.state, v.cure_by) == (ViolationState.OPEN, None)
    step = WorkflowEvent.objects.filter(workflow="violation", object_id=str(v.pk)).last()
    assert (step.action, step.actor) == ("home_sold", None)
    today = timezone.localdate()
    assert f"The home was sold on {today:%B %-d, %Y}" in step.note
    assert "addressed to the former owner" in step.note
    assert "The earlier date to fix it by was" in step.note
    # Audited by the portal itself, ids only (never a name or the note).
    event = AuditEvent.objects.filter(action="violation.home_sold").get()
    assert event.actor is None
    assert set(event.metadata) == {"object_id", "from", "to"}
    told = [m for m in mail.outbox if "home sold" in m.subject]
    assert told and w["board"].email in {a for m in told for a in m.to}
    assert all(w["seller"].person.display_name not in m.body for m in told)


def test_the_buyer_sees_nothing_until_their_own_notice_and_it_is_in_their_name(client, w):
    """Never the seller's name or the seller's date on what the buyer gets."""
    _sell(w)
    client.force_login(w["buyer"])
    assert client.get(reverse("violation_detail", args=[w["v"].pk])).status_code == 404
    assert client.get(reverse("violation_letter", args=[w["v"].pk])).status_code == 404
    # The board's usual step: the notice is now the new owner's, with a new date.
    v = services.VIOLATION.apply(_fresh(w["v"]), "send_notice", actor=w["board"])
    assert v.cure_by == timezone.localdate() + timezone.timedelta(days=14)
    got = client.get(reverse("violation_letter", args=[v.pk]))
    assert got.status_code == 200
    text = pdf_text(got.content)
    assert w["buyer"].person.display_name in text
    assert w["seller"].person.display_name not in text
    # It is the buyer's to answer from here on.
    services.respond(v, text="Moved it today", actor=w["buyer"])
    assert _fresh(v).state == ViolationState.RESPONDED


def test_the_seller_keeps_their_own_notice_after_the_buyer_gets_theirs(client, w):
    """Once the board sends the new owner a notice, the record's date and
    addressee are the buyer's. The seller still reads theirs as it stood: the
    status then, their own letter in their own name, never the buyer's."""
    v = w["v"]
    services.respond(v, text="It is my brother's boat", actor=w["seller"])
    _sell(w)
    v = services.VIOLATION.apply(_fresh(v), "send_notice", actor=w["board"])
    services.respond(v, text="Sold the boat", actor=w["buyer"])
    client.force_login(w["seller"])
    page = client.get(reverse("violation_detail", args=[v.pk]))
    assert page.status_code == 200
    html = page.content.decode()
    assert "It is my brother" in html and "Sold the boat" not in html
    assert "Owner responded" in html  # as it stood when they left
    assert "Please fix by" not in html  # the date on the record is the buyer's
    letter = pdf_text(client.get(reverse("violation_letter", args=[v.pk])).content)
    assert w["seller"].person.display_name in letter
    assert w["buyer"].person.display_name not in letter
    assert f"Please correct this by {w['v'].cure_by:%B %-d, %Y}" in letter  # their own (#746)
    # The buyer never reads the seller's response.
    client.force_login(w["buyer"])
    assert (
        "It is my brother"
        not in client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    )


def test_the_seller_does_not_see_what_is_added_after_the_sale(client, w):
    v = w["v"]
    _sell(w)
    # After the sale the board adds evidence and a follow-up note.
    client.force_login(w["board"])
    client.post(reverse("violation_photo", args=[v.pk]), {"file": png("after-sale.png")})
    later = attachments_for(v).get()
    client.force_login(w["seller"])
    page = client.get(reverse("violation_detail", args=[v.pk]))
    assert page.status_code == 200
    html = page.content.decode()
    assert "after-sale.png" not in html
    assert "Home sold: a new notice is needed" not in html
    assert "Notice sent" in html  # the status when they left
    with mock.patch("documents.attachments.scan_allows_download", return_value=True):
        assert client.get(reverse("violation_file", args=[v.pk, later.pk])).status_code == 404
        # The board still opens it.
        client.force_login(w["board"])
        assert client.get(reverse("violation_file", args=[v.pk, later.pk])).status_code == 200
    client.force_login(w["seller"])
    whole = client.get(reverse("timeline_violation", args=[v.pk])).content.decode()
    assert "after-sale.png" not in whole
    assert "Home sold" not in whole


def test_the_seller_still_opens_a_photo_from_their_own_time(client, w):
    v = w["v"]
    client.force_login(w["seller"])
    client.post(reverse("violation_photo", args=[v.pk]), {"file": png("moved.png")})
    mine = attachments_for(v).get()
    _sell(w)
    with mock.patch("documents.attachments.scan_allows_download", return_value=True):
        assert client.get(reverse("violation_file", args=[v.pk, mine.pk])).status_code == 200
    assert "moved.png" in client.get(reverse("violation_detail", args=[v.pk])).content.decode()


def test_the_board_page_shows_the_line_and_offers_send_notice(client, w):
    _sell(w)
    client.force_login(w["board"])
    html = client.get(reverse("violation_detail", args=[w["v"].pk])).content.decode()
    assert "addressed to the former owner" in html
    assert 'data-testid="wf-step-send_notice"' in html
    # No letter to send in the seller's name meanwhile... the old one stays the seller's.
    assert w["seller"].person.display_name in pdf_text(services.notice_letter(_fresh(w["v"])))


def test_adding_a_co_owner_changes_nothing(w):
    community.transfer_lot(
        w["lot"], new_owners=[w["seller"].person, w["buyer"].person], actor=w["board"]
    )
    v = _fresh(w["v"])
    assert v.state == ViolationState.NOTICED and v.cure_by is not None


def test_a_notice_not_yet_sent_and_a_closed_one_are_untouched(w):
    reported = services.report(
        lot=w["lot"], category="trash", description="Bins at curb", actor=w["board"]
    )
    services.VIOLATION.apply(w["v"], "mark_cured", actor=w["board"])
    _sell(w)
    assert _fresh(reported).state == ViolationState.OPEN
    assert _fresh(w["v"]).state == ViolationState.CURED
    assert not WorkflowEvent.objects.filter(workflow="violation", action="home_sold").exists()


def test_the_daily_pass_catches_a_sale_entered_step_by_step(w):
    with system_access("test"):
        Ownership.objects.filter(lot=w["lot"], person=w["seller"].person).update(
            start_date=timezone.localdate() - timezone.timedelta(days=30),
            end_date=timezone.localdate(),
        )
        # The notice went out while they owned the home.
        Violation.objects.filter(pk=w["v"].pk).update(
            noticed_at=timezone.now() - timezone.timedelta(days=5)
        )
    assert services.home_sold() == 1
    assert _fresh(w["v"]).state == ViolationState.OPEN
    assert services.home_sold() == 0


@pytest.mark.parametrize("who", ["board", "manager", "seller"])
def test_no_person_can_take_the_sale_step(w, who):
    assert "home_sold" not in [t.action for t in services.VIOLATION.available(w["v"], w[who])]
    with pytest.raises((WorkflowError, PermissionDenied)):
        services.VIOLATION.apply(w["v"], "home_sold", actor=w[who], note="x")
    assert _fresh(w["v"]).state == ViolationState.NOTICED


def test_a_sale_recorded_late_also_restarts_a_notice_sent_after_the_deed_date(client, w):
    """The deed is dated before the notice, but the portal still knew the
    seller as the owner: the notice was theirs, never the buyer's."""
    community.transfer_lot(
        w["lot"],
        new_owners=[w["buyer"].person],
        transfer_date=timezone.localdate() - timezone.timedelta(days=5),
        actor=w["board"],
        contribution=EXEMPT,
    )
    assert _fresh(w["v"]).state == ViolationState.OPEN
    # The buyer sees nothing of it until the board sends them one.
    client.force_login(w["buyer"])
    for name in ("violation_detail", "violation_letter", "timeline_violation"):
        assert client.get(reverse(name, args=[w["v"].pk])).status_code == 404
    assert not Violation.objects.for_user(w["buyer"]).exists()
    with transaction.atomic():  # nor when the board withdraws it instead
        services.VIOLATION.apply(_fresh(w["v"]), "dismiss", actor=w["board"], note="Moot (test)")
        assert not Violation.objects.for_user(w["buyer"]).exists()
        transaction.set_rollback(True)
    services.VIOLATION.apply(_fresh(w["v"]), "send_notice", actor=w["board"])
    assert Violation.objects.for_user(w["buyer"]).count() == 1


def test_the_sellers_lists_never_show_the_buyers_status_or_date(client, w):
    _sell(w)
    v = services.VIOLATION.apply(_fresh(w["v"]), "send_notice", actor=w["board"])
    v = services.VIOLATION.apply(
        v, "schedule_hearing", actor=w["board"], note="January 5, 7 PM (test)"
    )
    client.force_login(w["seller"])
    (row,) = services.rows_as_read(w["seller"], Violation.objects.for_user(w["seller"]))
    assert (row.state, row.cure_by) == (ViolationState.NOTICED, None)
    assert abs(row.noticed_at - w["v"].noticed_at) < timezone.timedelta(seconds=1)
    assert row.noticed_at < v.noticed_at
    history = client.get(reverse("my_history")).content.decode()
    assert "Notice sent" in history and "Hearing" not in history
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert "Notice sent" in page and "Hearing" not in page  # the stages strip too


def test_a_notice_sent_to_the_buyer_meanwhile_is_not_taken_back(w):
    """The daily pass read the seller's notice just before the board sent the
    buyer theirs: the locked record decides."""
    stale = _fresh(w["v"])
    _sell(w)
    services.VIOLATION.apply(_fresh(w["v"]), "send_notice", actor=w["board"])
    with system_access("test"):  # owned long before the notice, sold since
        assert services._restart_for_buyer(stale) == 0
    v = _fresh(w["v"])
    assert v.state == ViolationState.NOTICED and v.cure_by is not None


def test_buying_the_home_back_next_month_is_still_a_sale_today(w):
    _sell(w)
    with system_access("test"):
        Ownership.objects.create(
            lot=w["lot"],
            person=w["seller"].person,
            start_date=timezone.localdate() + timezone.timedelta(days=30),
        )
    assert community.owners_all_left(w["lot"].pk, w["v"].noticed_at) == timezone.localdate()


def test_the_buyer_never_reads_the_sellers_steps_or_photos(client, w):
    v = w["v"]
    client.force_login(w["seller"])
    client.post(reverse("violation_photo", args=[v.pk]), {"file": png("sellers.png")})
    client.force_login(w["board"])
    client.post(reverse("violation_photo", args=[v.pk]), {"file": png("boards.png")})
    services.VIOLATION.apply(v, "schedule_hearing", actor=w["board"], note="The sellers' hearing")
    _sell(w)
    services.VIOLATION.apply(_fresh(v), "send_notice", actor=w["board"])
    files = {f.original_filename: f for f in attachments_for(v)}
    assert set(files) == {"sellers.png", "boards.png"}
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert "The sellers&#x27; hearing" in page  # the board reads it all
    client.force_login(w["buyer"])
    page = client.get(reverse("violation_detail", args=[v.pk])).content.decode()
    assert "sellers&#x27; hearing" not in page and "former owner" not in page
    assert "Hearing" not in page  # nor on the stages strip
    whole = client.get(reverse("timeline_violation", args=[v.pk])).content.decode()
    assert "sellers&#x27; hearing" not in whole and "former owner" not in whole
    assert "sellers.png" not in whole and "boards.png" in whole
    found = client.get(reverse("search"), {"q": "Boat"}).content.decode()
    assert f"Violation #{v.pk}" in found
    readable = {f.pk for f in services.readable_files(w["buyer"], v, files.values())}
    assert readable == {files["boards.png"].pk}
    got = client.get(reverse("violation_file", args=[v.pk, files["sellers.png"].pk]))
    assert got.status_code == 404
