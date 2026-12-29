"""0.69.0 (owner 2026-12-03, WD-BOARD-013, WP-BOARD-023), reshaped by b083
(owner 2026-12-07): setup runs in seven plain sections, six steps carry a
"Needed before opening" tag, two counts used everywhere, every step says what
skipping means, and long steps are split."""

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


def test_the_needed_steps_are_the_six_plus_homes():
    needed = [s.key for s in setup.STEPS if s.needed]
    assert sorted(needed) == sorted(setup.BEFORE_OPENING)
    assert len(needed) == 7  # the six of 0.69.0 and Homes and owners (b083)
    assert setup.KEYS[-1] == "review"


def test_every_step_but_review_says_what_skipping_means():
    for s in setup.STEPS:
        if s.kind != setup.REVIEW:
            assert s.skip, f"{s.key} has no skip note"
            assert len(s.skip) < 120, f"{s.key}: one line"


def test_every_step_is_in_exactly_one_section():
    listed = [k for _, _, keys in setup.SECTIONS for k in keys]
    assert len(listed) == len(set(listed)), "a step is in two sections"
    work = [s.key for s in setup.STEPS if s.kind != setup.REVIEW]
    assert sorted(listed) == sorted(work), "a step is in no section (or a section names a stranger)"
    # B4 (0.104.0): two steps split into seven; D-ASSISTANT +1; D-COMMUNITY-GUIDE +1; D-VOLUNTEER +1;
    # D-CONNECTOR +1
    assert len(work) == 45


def test_sections_are_in_the_owners_order_with_plain_titles():
    assert [t for _, t, _ in setup.SECTIONS] == [
        "Needed before opening",
        "Your community",
        "People and sign-in",
        "Email and notices",
        "Money: charges and payments",
        "Money: books and planning",
        "Running the community",
        "Server extras (for the sysadmin)",
    ]
    # B5 (0.104.0): the required path first, in BEFORE_OPENING's order.
    assert setup.SECTIONS[0][2] == setup.BEFORE_OPENING
    assert setup.SECTIONS[1][2] == ("documents", "branding", "features")
    assert not any(
        "later" in t.lower() or "optional" in t.lower() for t in setup.SECTION_TITLES.values()
    )


def test_moving_a_step_keeps_its_saved_state(board):
    """Progress is by key: a step that moved sections (inbox, privacy, server,
    notices...) still reads as done or skipped."""
    setup.start_run(actor=board)
    setup.record_step("privacy", actor=board)
    setup.record_step("server", actor=board)
    setup.record_step("inbox", actor=board)
    setup.record_step("signin", skipped=True, actor=board)
    states = setup.data_states(setup.current_run())
    assert states["privacy"] == states["server"] == states["inbox"] == "completed"
    prog = setup.progress(setup.current_run())
    assert states["signin"] == "skipped"  # a skipped step stays on the list
    homes = int(setup.homes_check()["ok"])  # done by the data, not a click
    assert prog["needed"]["done"] == 1 + homes and prog["all"]["done"] == 3 + homes


def test_counts_are_worked_out_from_the_data(board):
    prog = setup.progress(None)
    n = len(setup.BEFORE_OPENING)
    assert prog["needed"]["total"] == len(setup.needed_keys()) == n
    assert prog["all"]["total"] == len(setup.step_keys())
    assert prog["text"] == (
        f"Needed before opening: 0 of {n} done \u00b7 All steps: 0 of {prog['all']['total']} done"
    )


def test_the_progress_line_is_the_same_on_every_page(board, client):
    setup.start_run(actor=board)
    setup.record_step("community", actor=board)
    prog = setup.progress(setup.current_run())
    total = prog["all"]["total"]
    n, done = prog["needed"]["total"], prog["needed"]["done"]
    assert done >= 1
    sentence = (
        f"Needed before opening: {done} of {n} done \u00b7 All steps: {prog['all']['done']}"
        f" of {total} done"
    )
    assert prog["text"] == sentence
    assert sentence in client.get(reverse("settings_hub")).content.decode()
    assert sentence in client.get(reverse("setup_step", args=["server"])).content.decode()
    assert sentence in client.get(reverse("setup_step", args=["review"])).content.decode()


def test_ready_to_open_form_once_the_six_are_done(board):
    setup.start_run(actor=board)
    for k in setup.BEFORE_OPENING:
        setup.record_step(k, actor=board)
    prog = setup.progress(setup.current_run())
    assert prog["needed"]["left"] == 0
    assert prog["text"].startswith("Ready to open")
    n = len(setup.BEFORE_OPENING)
    assert f"All steps: {n} of {prog['all']['total']} done" in prog["text"]


def test_no_28_steps_then_step_30_sentence(board, client):
    page = client.get(reverse("settings_hub")).content.decode()
    assert "steps to go, then step" not in page
    assert "Optional, later" not in page
    assert "Your community" in page and "Server extras (for the sysadmin)" in page


def test_step_page_shows_section_position_tag_and_skip_note(board, client):
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert "Needed before opening" in page and "Step 3 of" in page
    assert 'data-testid="setup-needed-tag"' in page and "Needed before opening" in page
    assert 'data-testid="setup-skip-note"' in page
    other = client.get(reverse("setup_step", args=["branding"])).content.decode()
    assert "Your community" in other and "Optional, later" not in other
    assert 'data-testid="setup-needed-tag"' not in other


def test_the_required_path_lists_the_needed_steps_and_the_rest_wait(board, client):
    """B5 (0.104.0): the needed steps are listed first as the required path;
    the folded "Review when ready" list holds every other step."""
    page = client.get(reverse("settings_hub")).content.decode()
    required = page.split('data-testid="setup-required-path"', 1)[1].split("</ol>", 1)[0]
    for key in setup.BEFORE_OPENING:
        assert reverse("setup_step", args=[key]) in required, key
    later = page.split('data-testid="setup-all-steps"', 1)[1].split("</details>", 1)[0]
    assert 'data-testid="setup-needed-tag"' not in later
    for key in setup.BEFORE_OPENING:
        assert reverse("setup_step", args=[key]) + '"' not in later, key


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
    [
        "reimbursements",
        "projects_claims",
        "governance_records",
        "votes",
        "board_decisions",
        "governance_calendar",
        "resale",
        "offices",
    ],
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
    for key in setup.SPLIT_FROM:
        assert us_law.for_step(key) == us_law.for_step("governance"), key


def test_the_required_path_is_what_setup_needs(board):
    """B5 (0.104.0, owner 2026-12-12): the needed steps are the work a run
    must complete; the rest are reviewed when ready. Initial setup mode (D112)
    still ends only when every step is done or a board member ends it."""
    setup.start_run(actor=board)
    assert set(setup.WORK_STEPS) == set(setup.BEFORE_OPENING)
    for k in setup.needed_keys():
        setup.record_step(k, actor=board)
    assert setup.progress(setup.current_run())["needed"]["left"] == 0
    assert setup.steps_left(setup.current_run()) == 0
    assert setup.progress(setup.current_run())["all"]["left"] > 0
    # Initial setup mode still waits for every step (D112, owner 2026-12-12).
    assert setup.every_step_left(setup.current_run()) > 0
    from core import setup_mode

    assert not setup_mode.setup_complete()


# --- Homes and owners (b083, coordinator addition) -----------------------------------------


def test_homes_step_is_second_in_the_first_section_and_needed():
    assert setup.KEYS[:2] == ["community", "homes"]
    step = setup.BY_KEY["homes"]
    assert step.section == "opening" and step.needed and step.title == "Homes and owners"
    assert step.skip and "no one can be invited" in step.skip


def test_homes_step_is_done_by_the_data_not_a_click(board):
    from community.models import Lot

    # The board fixture's one home has an address and a current owner.
    assert setup.homes_check()["ok"]
    setup.start_run(actor=board)
    assert setup.data_states(setup.current_run())["homes"] == "completed"
    assert "homes" not in setup.step_states(setup.current_run())  # records are clicks only
    # Unsold homes and lots with no address are normal: counted, never a blocker.
    Lot.objects.create(number=99, street_address="")
    check = setup.homes_check()
    assert check["ok"] and check["no_address"] == 1 and check["no_owner"] == 1
    assert setup.data_states(setup.current_run())["homes"] == "completed"


def test_homes_step_is_not_done_until_a_home_has_an_owner(board):
    from community.models import Lot, Ownership

    Ownership.objects.unscoped("test").update(end_date="2000-01-02", start_date="2000-01-01")
    assert setup.homes_check()["total"] >= 1 and not setup.homes_check()["ok"]
    setup.start_run(actor=board)
    assert "homes" not in setup.data_states(setup.current_run())
    assert Lot.objects.unscoped("test").exists()


def test_homes_info_shows_on_the_step_and_the_review_without_blocking(board, client):
    from community.models import Lot

    Lot.objects.create(number=98, street_address="")
    page = client.get(reverse("setup_step", args=["homes"])).content.decode()
    assert "without an owner yet" in page and "without an address yet" in page
    review = client.get(reverse("setup_step", args=["review"])).content.decode()
    assert 'data-testid="review-homes-info"' in review


def test_homes_step_page_links_and_status(board, client):
    page = client.get(reverse("setup_step", args=["homes"])).content.decode()
    assert 'data-testid="setup-homes"' in page
    assert reverse("register_import") in page and reverse("lot_list") in page
