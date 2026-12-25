"""The Setup guide's redesign (B3-B5, owner 2026-12-12, approved from the
screenshots): the required path first and the rest "Review when ready", the
two long steps split, one row per setting, the group's defaults in one press
and every matching proposal accepted at once. Fictional data only."""

from __future__ import annotations

import html
from unittest import mock

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community import setup
from community.models import GoverningRule
from community.setup_views import _slug
from community.tests.factories import LotFactory, make_member
from community.tests.test_setup_documents import _item, _read

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def paid_plan():
    with mock.patch("core.ai.paid_key", return_value=True):
        yield


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


def _url(key):
    return reverse("setup_step", args=[key])


def _switches(key) -> dict[str, str]:
    """The step's feature switches as a browser posts them (left as they are)."""
    from core import features

    return {f"feature__{k}": "on" for k in setup.BY_KEY[key].features if features.enabled(k)}


def _page(client, key):
    response = client.get(_url(key))
    assert response.status_code == 200
    return html.unescape(response.content.decode())


# --- B5: the required path ---------------------------------------------------------------


def test_the_required_path_comes_first_and_is_the_work_a_run_needs():
    assert setup.KEYS[: len(setup.BEFORE_OPENING)] == list(setup.BEFORE_OPENING)
    assert setup.SECTIONS[0][0] == setup.OPENING_SECTION
    assert list(setup.BEFORE_OPENING) == setup.WORK_STEPS


def test_the_settings_card_folds_the_rest_under_review_when_ready(client, board):
    page = html.unescape(client.get(reverse("settings_hub")).content.decode())
    required = page.split('data-testid="setup-required-path"', 1)[1].split("</ol>", 1)[0]
    later = page.split('data-testid="setup-all-steps"', 1)[1].split("</details>", 1)[0]
    assert "Review when ready (" in later
    assert _url("votes") in later and _url("votes") not in required
    assert _url("charge") in required and _url("charge") + '"' not in later


def test_the_step_list_shows_settings_and_what_needs_checking(client, board):
    counts = setup.step_rule_counts()
    assert counts["votes"]["settings"] == len(setup.visible_rules("votes"))
    assert 0 <= counts["votes"]["attention"] <= counts["votes"]["settings"]
    page = _page(client, "votes")
    assert 'data-testid="setup-later-title"' in page
    assert 'data-testid="setup-step-counts"' in page


# --- B4: the split steps ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "group"),
    [
        ("governance", "Meetings"),
        ("votes", "Voting thresholds"),
        ("board_decisions", "Board decisions"),
        ("governance_calendar", "Operational calendar"),
        ("governance_records", "Records"),
        ("resale", "Resale"),
        ("offices", "Board offices"),
    ],
)
def test_each_split_step_holds_its_groups(key, group):
    assert group in setup.BY_KEY[key].groups
    assert {s.group for s in setup.rules_for(key)} <= set(setup.BY_KEY[key].groups)


def test_a_run_recorded_before_the_split_keeps_its_progress(board):
    """Migration 0051 copies the old step's latest record to each new step,
    at the same time and by the same person, once per run."""
    import importlib

    from django.apps import apps

    from community.models import SetupStepRecord

    carry_over = importlib.import_module("community.migrations.0051_setup_split_steps").carry_over
    setup.record_step("governance", actor=board)
    setup.record_step("governance_records", skipped=True, actor=board)
    carry_over(apps, None)
    carry_over(apps, None)  # running again adds nothing
    run = setup.current_run()
    assert SetupStepRecord.objects.filter(run=run, step="votes").count() == 1
    assert SetupStepRecord.objects.get(run=run, step="offices").by == board
    states = setup.step_states(run)
    for key in ("votes", "board_decisions", "governance_calendar"):
        assert states[key] == "completed", key
    for key in ("resale", "offices"):
        assert states[key] == "skipped", key
    # A record of its own wins.
    setup.record_step("resale", actor=board)
    assert setup.step_states(setup.current_run())["resale"] == "completed"


# --- B3: one row per setting --------------------------------------------------------------


def test_each_setting_is_one_row_with_value_citation_and_about(client, board):
    page = _page(client, "votes")
    row = page.split('id="rule-vote.min_open_days"', 1)[1].split('<div class="setup-rule"', 1)[0]
    assert 'class="setup-row-value"' in row and 'class="setup-row-citation"' in row
    assert 'data-testid="setup-about"' in row and "About this" in row
    assert ">Citation<" in row and "Citation for: " not in row.split("<input", 1)[0][-200:]


def test_a_proposal_is_one_use_button_with_check_or_correct(client, board):
    _read(board, [_item()])
    page = _page(client, "late_fees")
    row = page.split('id="rule-late_fee.cents"', 1)[1].split('<div class="setup-rule"', 1)[0]
    assert 'data-testid="setup-proposal-use"' in row and "Use $25.00 (" in row
    assert "Check or correct" in row and "Reject" in row


# --- B5: group defaults and matching proposals ------------------------------------------


def test_use_the_defaults_records_the_groups_empty_defaults_and_stays(client, board):
    # Votes and elections: the Voting group's operational and board's-call
    # settings take their default; one needing a citation stays flagged.
    specs = [s for s in setup.visible_rules("votes") if s.group == "Voting"]
    assert specs
    response = client.post(_url("votes"), {"group_defaults": "Voting", **_switches("votes")})
    assert response.status_code == 302 and response["Location"] == _url("votes")
    from community.rules import default_of, needs_citation

    for spec in specs:
        row = GoverningRule.objects.filter(key=spec.key).first()
        if default_of(spec) in (None, "") or needs_citation(spec):
            continue
        assert row is not None and row.value == default_of(spec), spec.key
    # Nothing needing a citation was recorded without one.
    for row in GoverningRule.objects.all():
        from community.rules import REGISTRY

        if needs_citation(REGISTRY[row.key]):
            assert row.citation, row.key
    # The step is not marked done by it.
    assert "votes" not in setup.step_states(setup.current_run())


def test_use_the_defaults_never_touches_a_recorded_value(client, board):
    from community import services
    from core.policy import SYSTEM

    services.set_rule(key="vote.min_open_days", value="12", citation="Bylaws § 2.11", actor=SYSTEM)
    client.post(
        _url("votes"),
        {
            "group_defaults": "Voting",
            **_switches("votes"),
            f"{_slug('vote.min_open_days')}__value": "12",
            f"{_slug('vote.min_open_days')}__citation": "Bylaws § 2.11",
        },
    )
    assert GoverningRule.objects.get(key="vote.min_open_days").value == "12"


def test_accept_every_matching_proposal(client, board):
    _read(board, [_item()])
    page = _page(client, "late_fees")
    assert 'data-testid="setup-accept-matching"' in page
    pk = page.split('name="shown" value="', 1)[1].split('"', 1)[0]
    response = client.post(_url("late_fees"), {"proposal_action": "confirm_shown", "shown": pk})
    assert response.status_code == 302
    assert GoverningRule.objects.get(key="late_fee.cents").value == "2500"
    assert AuditEvent.objects.filter(action="community.rule_changed").exists()


def test_a_board_member_only(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.post(_url("votes"), {"group_defaults": "Voting"}).status_code in (403, 404)


def test_a_run_after_the_split_does_not_carry_meetings_over(board):
    """0.104.0 review BUG-003: saving Meetings never marks the new steps done."""
    setup.start_run(actor=board)
    setup.record_step("governance", actor=board)
    states = setup.step_states(setup.current_run())
    assert states["governance"] == "completed"
    assert "votes" not in states and "board_decisions" not in states


def test_a_list_of_choices_takes_the_whole_row(client, board):
    """Walk (0.104.0): a long list of choices beside a short citation left an
    empty gap; such a setting's value takes the whole row, its citation and
    notes beneath."""
    page = _page(client, "resale")
    row = page.split('id="rule-resale.capital_contribution_exemptions"', 1)[1].split(">", 1)[0]
    assert "data-wide" in row
    plain = page.split('id="rule-resale.capital_contribution_cents"', 1)[1].split(">", 1)[0]
    assert "data-wide" not in plain
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    wide = ".setup-fold-body > .setup-rule[data-wide] .setup-row-value { grid-column: 1 / -1; }"
    assert wide in css
