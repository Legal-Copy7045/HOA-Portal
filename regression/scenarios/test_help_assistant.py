"""Persona walks for D-ASSISTANT (owner 2026-12-17): the help assistant.

Each persona opens Ask Acorn and asks through the real page with Gemini faked:
residents, the board and the manager get an answer quoted from the fictional
Declaration; the auditor, the sysadmin and the former owner are refused with 403 and a
visitor is sent to sign in. "What people asked" opens for board members only (no
names). Each is guided only through steps it may take (D-ASSISTANT-HOWTO). Asking adds a nameless question and one count; nothing else changes. All data
is fictional."""

from __future__ import annotations

import html
import re
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

pytestmark = pytest.mark.django_db

FUNCTION = "help.assistant"
ASKS = {
    "president",
    "treasurer",
    "secretary",
    "director",
    "manager",
    "arc_reviewer",
    "sole_owner",
    "tenant",
    "view_only",
}
REFUSED = {"auditor", "sysadmin", "former_owner"}
REVIEWS = {"president", "treasurer", "secretary", "director"}
FENCE = "No fence may be taller than five (5) feet (fictional text)."
DECLARATION = f"DECLARATION (FICTIONAL PERSONA TEST)\n\n5.1\nUse of Lots.\n\n(c)\n{FENCE}\n"


@pytest.fixture
def assistant_on(world):
    from community import docread
    from core import features
    from core.policy import SYSTEM

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature("help_assistant", True, actor=SYSTEM)
        upload = SimpleUploadedFile("d.txt", DECLARATION.encode(), content_type="text/plain")
        docread.upload("declaration", upload, actor=world.user("president"))
        yield


def _fake(question, passages, pages, **_settings):  # thinking= (D-ASSISTANT-THINKING)
    fence = next(p["id"] for p in passages if p["label"].endswith("5.1(c)"))
    return {
        "found": True,
        "summary": "No fence may be taller than five feet.",
        "passages": [fence],
        "next_step": "none",
        "intent": "none",
    }


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", sorted(ASKS | REFUSED))
def test_each_persona_asks_or_is_refused(world, as_, who, assistant_on):
    from community.models import AssistantQuestion, AssistantUse

    client = as_(who)
    with mock.patch("core.ai.answer_question", side_effect=_fake):
        page = client.get(reverse("assistant"))
        asked = client.post(reverse("assistant"), {"question": "How tall can a fence be?"})
    if who in REFUSED:
        assert page.status_code == 403 and asked.status_code == 403, who
        assert not AssistantQuestion.objects.exists()
    else:
        assert page.status_code == 200 and asked.status_code == 200, who
        assert FENCE in asked.content.decode(), who
        question = AssistantQuestion.objects.get()
        assert question.text == "How tall can a fence be?" and not hasattr(question, "user")
        assert AssistantUse.objects.count() == 1
    review = client.get(reverse("assistant_asked"))
    assert review.status_code == (200 if who in REVIEWS else 403), (who, review.status_code)


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", sorted(ASKS))
def test_each_persona_is_guided_only_through_its_own_steps(world, as_, who, assistant_on):
    """Asked how to do the board's work, a resident is never sent or shown its steps."""
    from community import howtos
    from core import policy

    client, sent = as_(who), []

    def guide(question, passages, pages, *, guides=(), **_settings):
        sent.extend(g["title"] for g in guides)
        # A line that doesn't hold up: the portal's own steps show under its own words.
        return {
            "found": True,
            "summary": "Fly to the moon.",
            "passages": [],
            "guides": [g["id"] for g in guides if g["title"] in picks],
            "next_step": "none",
            "intent": "none",
        }

    picks = {"Decide something by written consent", "Approve an invoice"}
    picks.add("Ask the board a question or report a problem")
    asked = (
        "How do I decide something by written consent?",
        "How do I approve an invoice?",
        "How do I ask the board a question?",
    )
    with mock.patch("core.ai.answer_question", side_effect=guide):
        pages = [client.post(reverse("assistant"), {"question": q}) for q in asked]
    assert all(page.status_code == 200 for page in pages), who
    by_title = {h.title: h for h in howtos.all_howtos()}
    for title in sent:
        howto = by_title[title]
        # Board and staff also get the titles of others' tasks; a resident only their own.
        if who in ("sole_owner", "tenant", "view_only"):
            assert any(policy.can(world.user(who), p) for p in howto.permissions), title
    # The steps shown are only ever those this person may take.
    text = html.unescape("".join(page.content.decode() for page in pages))
    text = re.sub(r'data-testid="assistant-others">.*?</p>', "", text)
    shown = [t for t in picks if f"<strong>{t}</strong>" in text]
    for title in shown:
        howto = by_title[title]
        assert any(policy.can(world.user(who), p) for p in howto.permissions), (who, title)
    if who == "sole_owner":
        shown = pages[-1].content.decode()
        assert 'data-testid="assistant-steps"' in shown and "Fly to the moon" not in shown


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, assistant_on):
    client = as_("anonymous")
    for url in (reverse("assistant"), reverse("assistant_asked")):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]
    # Nothing was asked or counted on the visitor's behalf.
    from community.models import AssistantQuestion, AssistantUse

    assert not AssistantQuestion.objects.exists() and not AssistantUse.objects.exists()
