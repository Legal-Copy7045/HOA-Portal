"""Persona walks for D-HELPER-INSIGHTS (owner 2026-12-18): Helper insights.

An owner asks Acorn through the real page with Gemini faked; the sysadmin then
opens Helper insights and sees the question counted by topic, with nothing that
names who asked. The board, the manager, the auditor and owners are refused with
403 and a visitor is sent to sign in. Opening the page changes nothing. All data
is fictional."""

# ruff: noqa: F811  (the fixture comes from test_help_assistant)
from __future__ import annotations

from unittest import mock

import pytest
from django.urls import reverse

from regression.scenarios.test_help_assistant import _fake, assistant_on  # noqa: F401

pytestmark = pytest.mark.django_db

FUNCTION = "sysadmin.helper_insights"
REFUSED = ("president", "manager", "auditor", "sole_owner", "phone_only")


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_sees_counts_and_never_who_asked(world, as_, effects, who, assistant_on):
    from community.models import AssistantTally

    owner = as_("sole_owner")
    with mock.patch("core.ai.answer_question", side_effect=_fake):
        assert (
            owner.post(reverse("assistant"), {"question": "How tall can a fence be?"}).status_code
            == 200
        )
    assert AssistantTally.objects.filter(dimension="topic", value="arc", count=1).exists()
    effects.mark()
    page = as_(who).get(reverse("helper_insights"))
    html = page.content.decode()
    assert page.status_code == 200
    assert 'data-testid="hi-topic-arc"' in html
    assert world["sole_owner"].email not in html
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", REFUSED)
def test_everyone_else_is_refused(world, as_, effects, who):
    effects.mark()
    assert as_(who).get(reverse("helper_insights")).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_):
    from django.utils import timezone

    from community.models import AssistantTally

    AssistantTally.objects.create(day=timezone.localdate(), dimension="topic", value="arc", count=4)
    before = AssistantTally.objects.count()
    response = as_("anonymous").get(reverse("helper_insights"))
    assert response.status_code == 302 and "login" in response["Location"]
    # Nothing is shown or counted for a visitor: no figures, no new rows.
    assert b"fences, sheds" not in response.content
    assert AssistantTally.objects.count() == before
