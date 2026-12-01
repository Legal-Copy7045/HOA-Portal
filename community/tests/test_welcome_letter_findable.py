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


# --- The editor is full width (owner 2026-12-01) ----------------------------------------------


def _tree(client, user):
    from lxml import html

    client.force_login(user)
    return html.fromstring(client.get(reverse("letters_settings")).content.decode())


def test_the_welcome_letter_has_its_own_full_width_card_outside_the_split(client, w):
    tree = _tree(client, w["board"])
    card = tree.get_element_by_id("welcome-letter")
    assert "letter-wording" in card.get("class")
    assert not card.xpath("ancestor::*[contains(concat(' ', @class, ' '), ' split ')]")
    body = card.xpath(".//textarea[@name='body']")[0]
    assert "wording" in body.get("class") and int(body.get("rows")) >= 18
    assert "wording" in card.xpath(".//input[@name='subject']")[0].get("class")
    # The placeholders beside the editor; Save, Preview and the unsaved note kept.
    assert card.xpath(
        ".//*[contains(@class, 'letter-editor')]//aside[@data-testid='welcome-placeholders']"
    )
    assert card.xpath(".//a[@data-testid='welcome-preview']")
    assert card.xpath(".//*[@data-unsaved-note]") and card.xpath(".//form[@data-warn-unsaved]")


def test_statement_and_notice_wording_are_full_width_too(client, w):
    tree = _tree(client, w["board"])
    cards = tree.xpath(
        "//section[contains(@class, 'letter-wording')][starts-with(@data-testid, 'wording-')]"
    )
    assert cards
    for card in cards:
        assert not card.xpath("ancestor::*[contains(concat(' ', @class, ' '), ' split ')]")
        assert "wording" in card.xpath(".//textarea[@name='body']")[0].get("class")


def test_the_wide_wording_style_lifts_the_textarea_limit():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    assert ".letter-wording textarea.wording { max-width: none; width: 100%; }" in css.replace(
        ".letter-wording input.wording, ", ""
    )
