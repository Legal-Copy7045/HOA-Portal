"""Owners' requests acknowledged at once, with what they may already open
(D-ROUTINE-ANSWERS). Fictional data only."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from community.tests.factories import make_member
from core.scoping import system_access
from governance import routine_answers, services
from governance.models import RecordsRequest
from governance.tests import test_records_request_088
from operations import services as ops
from operations.standing_specs import ANSWERS
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
w = test_records_request_088.w


@pytest.fixture
def on(w):
    return turn_on(ANSWERS, by=w["board"], second=w["board2"])


def ask(w, text):
    mail.outbox.clear()
    with w["capture"](execute=True):
        req = services.submit_records_request(description=text, actor=w["owner"])
    with system_access("t"):
        return RecordsRequest.objects.get(pk=req.pk)


def to_owner():
    return [m for m in mail.outbox if "asker@example.com" in m.to]


def test_off_nothing_changes(w):
    assert ask(w, "The 2025 insurance policy").state == "submitted"


def test_a_records_request_is_acknowledged_with_documents_the_owner_may_open(w, on, client):
    w["doc"]("Insurance policy 2025")
    w["doc"]("Insurance claim notes", visibility="board")
    w["doc"]("Insurance letter", lot=w["other_lot"])
    req = ask(w, "The insurance policy")
    assert req.state == "in_progress"  # still open
    (told,) = to_owner()
    assert "Insurance policy 2025" in told.body
    assert "claim notes" not in told.body and "Insurance letter" not in told.body
    client.force_login(w["owner"])
    page = client.get(reverse("records_request_detail", args=[req.pk])).content.decode()
    assert "records-offered" in page and "Insurance policy 2025" in page
    client.force_login(w["other"])
    assert client.get(reverse("records_request_detail", args=[req.pk])).status_code == 404


def test_a_document_withdrawn_since_is_no_longer_offered(w, on):
    doc = w["doc"]("Insurance policy 2025")
    req = ask(w, "The insurance policy")
    assert routine_answers.offered(req) == [doc]
    doc.__class__.objects.unscoped("t").filter(pk=doc.pk).update(visibility="board")
    assert routine_answers.offered(req) == []


def test_another_request_whose_number_starts_the_same_changes_nothing(w, on):
    from operations import standing, standing_acts

    doc = w["doc"]("Insurance policy 2025")
    req = ask(w, "The insurance policy")
    standing_acts.record(standing.in_force(ANSWERS), f"records:{req.pk}0", documents=[])
    assert routine_answers.offered(req) == [doc]


def test_common_words_offer_nothing(w, on):
    w["doc"]("Letter to homeowners 2025")
    req = ask(w, "Please send me the letter about my home from 2025")
    assert req.state == "in_progress" and routine_answers.offered(req) == []


@pytest.mark.parametrize("kind,offers", [("general", True), ("billing", False)])
def test_an_owners_request_gets_an_email_and_stays_open(w, on, kind, offers):
    w["doc"]("Insurance policy 2025")
    mail.outbox.clear()
    with w["capture"](execute=True):
        req = ops.submit_request(
            lot=w["lot"],
            request_type=kind,
            subject="Insurance",
            description="Where is the insurance policy?",
            actor=w["owner"],
        )
    assert req.state == "submitted" and req.respond_by
    told = [m for m in to_owner() if f"Request #{req.pk} received" in m.subject]
    assert len(told) == 1
    assert ("Insurance policy 2025" in told[0].body) is offers
    assert "A person will answer it" in told[0].body


def test_what_it_did_is_on_the_page_of_automations(w, on, client):
    ask(w, "The insurance policy")
    client.force_login(w["board"])
    page = client.get(reverse("automations")).content.decode()
    assert "Acknowledged records request" in page
    client.force_login(make_member())
    assert client.get(reverse("automations")).status_code == 403
