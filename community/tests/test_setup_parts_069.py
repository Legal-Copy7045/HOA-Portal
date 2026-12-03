"""0.69.0 (owner 2026-12-03, WD-BOARD-013, WP-BOARD-023): setup has two parts,
"Before opening" and "Optional, later", one progress count per part used
everywhere, every step says what skipping means, and long steps are split."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community import setup
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


def test_before_opening_is_about_six_steps_and_comes_first():
    before = [s.key for s in setup.STEPS if s.part == setup.BEFORE]
    assert 5 <= len(before) <= 7
    assert setup.KEYS[: len(before)] == before
    assert setup.KEYS[-1] == "review"
    # Email, people, security, the charge and online payments are what the
    # portal needs to send letters, take payments and sign people in.
    assert {"community", "server", "people", "security", "charge", "payments"} <= set(before)


def test_every_step_but_review_says_what_skipping_means():
    for s in setup.STEPS:
        if s.kind != setup.REVIEW:
            assert s.skip, f"{s.key} has no skip note"
            assert len(s.skip) < 120, f"{s.key}: one line"


def test_the_two_parts_cover_every_step_once():
    both = setup.part_keys(setup.BEFORE) + setup.part_keys(setup.LATER)
    assert sorted(both) == sorted(k for k in setup.active_keys() if k != "review")


def test_one_count_per_part_is_the_same_on_every_page(board, client):
    setup.start_run(actor=board)
    setup.record_step("community", actor=board)
    prog = setup.progress(setup.current_run())
    total = prog[setup.BEFORE]["total"]
    sentence = f"Before opening: 1 of {total} steps done."
    assert prog["text"] == sentence
    assert sentence in client.get(reverse("settings_hub")).content.decode()
    assert sentence in client.get(reverse("setup_step", args=["server"])).content.decode()
    assert sentence in client.get(reverse("setup_step", args=["review"])).content.decode()


def test_no_28_steps_then_step_30_sentence(board, client):
    page = client.get(reverse("settings_hub")).content.decode()
    assert "steps to go, then step" not in page
    assert "Before opening" in page and "Optional, later" in page


def test_step_page_shows_part_position_and_skip_note(board, client):
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert "Before opening" in page and "Step 2 of" in page
    assert 'data-testid="setup-skip-note"' in page
    later = client.get(reverse("setup_step", args=["branding"])).content.decode()
    assert "Optional, later" in later and "Optional." in later


def test_save_and_next_button(board, client):
    page = client.get(reverse("setup_step", args=["charge"])).content.decode()
    assert "Save and next" in page and "Save and continue" not in page


def test_citation_is_explained_once(board, client):
    pages = {k: client.get(reverse("setup_step", args=[k])).content.decode() for k in setup.KEYS}
    with_note = [k for k, p in pages.items() if "What is a citation?" in p]
    assert with_note == ["charge"]
    assert any(spec.cited for spec in setup.visible_rules("charge"))


@pytest.mark.parametrize(
    "key",
    ["reimbursements", "projects_claims", "governance_records"],
)
def test_split_steps_exist_with_their_own_rules(key):
    assert key in setup.BY_KEY
    assert setup.rules_for(key)


def test_split_steps_keep_every_rule_on_exactly_one_step():
    seen: dict[str, str] = {}
    for step_key, specs in setup.assign_rules().items():
        for spec in specs:
            assert spec.key not in seen, f"{spec.key} on {seen[spec.key]} and {step_key}"
            seen[spec.key] = step_key


def test_split_steps_show_their_parents_law_notes():
    from community import us_law

    assert us_law.for_step("reimbursements") == us_law.for_step("money_extra")
    assert us_law.for_step("projects_claims") == us_law.for_step("finance_options")
    assert us_law.for_step("governance_records") == us_law.for_step("governance")


def test_setup_mode_still_ends_only_when_every_work_step_is_done(board):
    """The split changes how steps are counted for people, not what ends
    initial setup mode (D112)."""
    setup.start_run(actor=board)
    for k in setup.part_keys(setup.BEFORE):
        setup.record_step(k, actor=board)
    assert setup.progress(setup.current_run())[setup.BEFORE]["left"] == 0
    assert setup.steps_left(setup.current_run()) > 0
