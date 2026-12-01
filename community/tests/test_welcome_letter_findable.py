"""The welcome letter is easy to find (owner 2026-12-01): an "Edit the welcome
letter" link on the Roll-out page for whoever may edit it (letters.manage),
and a getting-started step "Review the welcome letter" for the board, done
once the board saved its own wording or the member marked it reviewed.
Fictional data only."""

from __future__ import annotations

from unittest import mock

import pytest
from django.urls import reverse

from community import checklist, welcome_letter
from community.tests import test_owner_help as base
from core import policy

pytestmark = pytest.mark.django_db

w = base.w


def _step(user):
    return next((s for s in checklist.steps(user) if s.key == "welcome_letter"), None)


def test_the_rollout_page_links_to_the_welcome_letter_for_letters_manage(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-testid="edit-welcome-letter"' in page
    assert reverse("letters_settings") + "#welcome-letter" in page


def test_without_letters_manage_the_link_is_not_shown(client, w):
    real = policy.can

    def can(user, perm, *args, **kwargs):
        return False if perm == "letters.manage" else real(user, perm, *args, **kwargs)

    client.force_login(w["board"])
    with mock.patch.object(policy, "can", can):
        page = client.get(reverse("rollout")).content.decode()
    assert "edit-welcome-letter" not in page


def test_the_letters_page_has_the_welcome_letter_anchor(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("letters_settings")).content.decode()
    assert 'id="welcome-letter"' in page


def test_the_board_gets_a_review_step_that_completes_when_marked(w):
    step = _step(w["board"])
    assert step is not None and not step.done
    assert step.url == reverse("letters_settings") + "#welcome-letter"
    assert _step(w["owner"]) is None  # owners never see it
    checklist.act(w["board"], step.action)
    assert _step(w["board"]).done


def test_the_review_step_is_done_once_the_board_saves_its_wording(w):
    assert not _step(w["board"]).done
    welcome_letter.save(subject="Welcome", body="Welcome to {association}.", actor=w["board"])
    assert _step(w["board"]).done
