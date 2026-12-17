"""Help assistant release B (owner 2026-12-17): the board, ARC and manager
guides by role (only the owners' guide in a board member's homeowner view),
the portal's current settings for the board, board links only in the board
view, vendor reviews filled by the portal (never "recommended by the HOA"),
amendments shown with the section they change (newest wins), and the
board's "What people asked" page without names. Gemini is faked."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from community import assistant, docread
from community import vendor_reviews as vr
from community.models import AssistantPassage, AssistantQuestion, VendorTrade
from community.tests.factories import LotFactory, make_member
from core import features
from core.models import FeatureSetting
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

DECLARATION = """DECLARATION FOR LAKEVIEW MEADOWS (FICTIONAL TEST)

5.1
Use of Lots.

(c)
No fence may be taller than five (5) feet or nearer the street than the front wall.
"""
AMENDMENT = """FIRST AMENDMENT (FICTIONAL TEST)

Section 1. Section 5.1(c) of the Declaration is amended to read: No fence may be taller
than four (4) feet or nearer the street than the front wall.
"""


def _txt(text, name):
    return SimpleUploadedFile(name, text.encode(), content_type="text/plain")


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="1 Hillcrest Way")])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="9 Hillcrest Way")])


@pytest.fixture
def on(board):
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        yield board


def _request(user, mode):
    request = RequestFactory().get("/")
    request.user = user
    request.session = {}
    return request, mock.patch("core.navigation.current_mode", return_value=mode)


def _ask(question, actor, request=None, **answer):
    sent = {}

    def fake(q, passages, pages):
        sent.update(question=q, passages=passages, pages=pages)
        reply = {"found": False, "summary": "", "passages": [], "next_step": "none"}
        reply["intent"] = "none"
        reply.update(answer)
        if callable(reply.get("passages")):
            reply["passages"] = reply["passages"](passages)
        return reply

    with mock.patch("core.ai.answer_question", side_effect=fake):
        return assistant.ask(question, actor=actor, request=request), sent


def test_guides_are_searched_by_role_and_view(on, owner):
    assistant.ensure_library()
    kinds = set(AssistantPassage.objects.filter(source="guide").values_list("kind", flat=True))
    assert {"owners", "board", "manager", "arc"} <= kinds
    assert assistant.allowed(owner)["guides"] == ["owners"]
    request, home = _request(on, "home")
    with home:
        assert assistant.allowed(on, request) == {"guides": ["owners"], "settings": False}
    request, board_mode = _request(on, "board")
    with board_mode:
        scope = assistant.allowed(on, request)
    assert "board" in scope["guides"] and scope["settings"] is True


def test_owners_never_get_board_guides_or_settings_sent(on, owner):
    _answer, sent = _ask("How do I approve an invoice and what is the late fee?", owner)
    labels = [p["label"] for p in sent["passages"]]
    assert labels and all(label.startswith(("Help guide:", "Declaration")) for label in labels), (
        labels
    )
    assert "invoices" not in sent["pages"] and "approval_rules" not in sent["pages"]


def test_board_view_gets_settings_and_board_links(on):
    request, board_mode = _request(on, "board")
    with board_mode:
        _answer, sent = _ask("Who approves an invoice payment?", on, request)
    assert any(p["label"].startswith("Approval rule:") for p in sent["passages"])
    assert "invoices" in sent["pages"]


def test_vendor_answers_come_from_published_reviews_only(on, owner, board):
    FeatureSetting.objects.update_or_create(key="vendor_reviews", defaults={"enabled": True})
    vr.ensure_default_trades()
    plumbing = VendorTrade.objects.get(name="Plumbing")
    work = {
        "rating": 4,
        "work_kind": "Fixed a leak",
        "worked_on": datetime.date.today().replace(day=1),
        "cost_band": "500_2000",
        "text": "On time and tidy, explained the work and the price before starting.",
        "hire_again": True,
    }
    lot = vr.writer_lots(owner)[0]
    published = vr.submit_review(
        actor=owner,
        vendor=None,
        new_vendor={"name": "Lakeview Pipes", "trade": plumbing},
        lot=lot,
        **work,
    )
    vr.decide(actor=board, review=published, approve=True)
    other = make_member(lots=[LotFactory()])
    vr.submit_review(  # waiting for the board: never shown
        actor=other,
        vendor=None,
        new_vendor={"name": "Pending Plumbers", "trade": plumbing},
        lot=vr.writer_lots(other)[0],
        **work,
    )
    answer, sent = _ask("Is there a recommended plumber?", owner, intent="vendors")
    text = " ".join(line.text for line in answer.mine.lines)
    assert "Lakeview Pipes (Plumbing): 4.0 of 5 from 1 review" in text
    assert "100% would hire again" in text
    assert "Pending Plumbers" not in text
    assert "not a recommendation from the association" in text
    assert "Lakeview Pipes" not in str(sent)  # vendor names never go to the AI


def test_an_amendment_is_shown_with_the_section_it_changes(on, owner):
    docread.upload("amendment", _txt(AMENDMENT, "a.txt"), title="First Amendment", actor=on)
    assistant.ensure_library()
    amendment = AssistantPassage.objects.get(kind="amendment", amends="5.1(c)")
    assert amendment.text.startswith("(Amends § 5.1(c), dated ")

    def cite_declaration(passages):
        return [next(p["id"] for p in passages if p["label"] == "Declaration § 5.1(c)")]

    answer, sent = _ask(
        "How tall can a fence be?",
        owner,
        found=True,
        summary="No fence may be taller than four (4) feet.",
        passages=cite_declaration,
    )
    assert any(p["text"].startswith("(Amends") for p in sent["passages"])
    assert [q.label for q in answer.quotes][-1].startswith("First Amendment")


def test_what_people_asked_shows_questions_without_names(client, on, owner):
    AssistantQuestion.objects.create(
        audience="resident", text="Can I keep chickens?", outcome="not_found"
    )
    client.force_login(owner)
    assert client.get(reverse("assistant_asked")).status_code == 403
    client.force_login(on)
    page = client.get(reverse("assistant_asked")).content.decode()
    assert "Can I keep chickens?" in page and "Resident" in page
    assert owner.person.display_name not in page
    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    assert client.get(reverse("assistant_asked")).status_code == 404
