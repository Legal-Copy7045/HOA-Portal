"""The Community setup wizard's order and contents (owner, 2026-12-02: "the
setup for the late fees went to 1099s and back again"; "decide what features
you want on, then configure them"; "validate what actually needs a
citation").

Each setting is on exactly one step, the steps go forward without jumping
back, a switched-off feature's step and settings are left out of setup, an
example is never saved for a person, and operational settings ask for no
citation."""

from __future__ import annotations

import html
import re

import pytest
from django.urls import reverse

from community import services, setup
from community.models import GoverningRule
from community.rules import (
    GOVERNING_GROUPS,
    OPERATIONAL_GROUPS,
    OPERATIONAL_KEYS,
    REGISTRY,
    rules_needing_attention,
)
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

# The order a person setting up a new association goes through. Changing it
# is a decision: change this list with it (docs/claude/ui-navigation.md).
ORDER = [
    # Needed before opening (B5, 0.104.0: the required path comes first)
    "community",
    "homes",
    "server",
    "people",
    "security",
    "charge",
    "payments",
    # Your community
    "documents",
    "branding",
    "features",
    # People and sign-in
    "signin",
    "privacy",
    # Email and notices
    "notices",
    "inbox",
    # Money: charges and payments
    "late_fees",
    "money_extra",
    "collections",
    "projects_claims",
    # Money: books and planning
    "books",
    "history",
    "reimbursements",
    "surplus",
    "finance_options",
    "anomalies",
    "vendors",
    # Running the community (B4, 0.104.0: two long steps split into seven)
    "governance",
    "votes",
    "board_decisions",
    "governance_calendar",
    "governance_records",
    "resale",
    "offices",
    "committees",
    "arc",
    "violations",
    "requests",
    "common_areas",
    "vendor_reviews",
    "volunteering",  # D-VOLUNTEER
    "help_assistant",  # D-ASSISTANT
    "claude_connector",  # D-CONNECTOR
    "community_guide",  # D-COMMUNITY-GUIDE
    "records",
    # Server extras (for the sysadmin)
    "site_use",
    "monitoring",
    "review",
]


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


@pytest.fixture
def every_feature_on():
    for f in features.FEATURES:
        if f.key not in features.SECURITY_FEATURES:
            features.set_feature(f.key, True, actor=SYSTEM)


def _url(key):
    return reverse("setup_step", args=[key])


def _page(client, key) -> str:
    response = client.get(_url(key))
    assert response.status_code == 200, key
    return html.unescape(response.content.decode())


def _switches(key) -> dict[str, str]:
    """The step's feature switches as they are (an unticked box is "off")."""
    return {f"feature__{k}": "on" for k in setup.BY_KEY[key].features if features.enabled(k)}


def _as_browser(page: str) -> dict[str, list[str]]:
    """What a browser posts for a step left as it is: its ticked boxes (the
    feature switches and the default ticks of a set of choices)."""
    out: dict[str, list[str]] = {}
    for tag in re.findall(r'<input type="checkbox"[^>]*>', page):
        if " checked" not in tag:
            continue
        name = re.search(r'name="([^"]+)"', tag).group(1)
        value = re.search(r'value="([^"]*)"', tag).group(1)
        out.setdefault(name, []).append(value)
    return out


def _rule_ids(page: str) -> set[str]:
    return set(re.findall(r'class="setup-rule" id="rule-([a-z0-9_.]+)"', page))


# --- Order ---------------------------------------------------------------------------------


def test_the_step_order_is_deliberate():
    assert setup.KEYS == ORDER


def test_features_come_before_every_step_that_sets_one_up_in_its_section():
    # Features closes "Your community"; the steps that switch a feature on
    # follow in later sections.
    first = setup.KEYS.index("features")
    for step in setup.STEPS:
        if step.requires and step.section != "community":
            assert setup.KEYS.index(step.key) > first, step.key


def test_back_and_next_follow_the_order(client, board, every_feature_on):
    keys = setup.active_keys()
    assert keys == ORDER
    for i, key in enumerate(keys):
        prev, nxt = setup.neighbours(key)
        assert prev == (keys[i - 1] if i else None)
        assert nxt == (keys[i + 1] if i + 1 < len(keys) else None)
    page = client.get(_url("money_extra")).content.decode()
    assert f'href="{_url("late_fees")}">Back' in page
    place, total, _part = setup.position("money_extra")
    assert f"Step {place} of {total}" in page
    response = client.post(_url("money_extra"), {"action": "skip"})
    assert response["Location"] == _url("collections")
    # B5: the last step of the required path goes on to Review.
    response = client.post(_url("payments"), {"action": "skip"})
    assert response["Location"] == _url("review")


def test_a_partly_completed_wizard_keeps_its_progress(client, board):
    """Progress is kept by step key: a run started before the new order
    keeps every step it completed or skipped, and resumes at the first step
    of the new order still to do."""
    for key in ("community", "charge", "late_fees", "arc"):
        setup.record_step(key, actor=board)
    setup.record_step("documents", skipped=True, actor=board)
    states = setup.step_states(setup.current_run())
    assert states == {
        "community": "completed",
        "charge": "completed",
        "late_fees": "completed",
        "arc": "completed",
        "documents": "skipped",
    }
    from community.setup_views import setup_front

    front = setup_front()
    # B5: it resumes on the required path (Homes and owners is done by the data).
    assert front["resume_url"] == _url("server")
    assert front["left"] == len(setup.active_work_steps()) - 2 - int(setup.homes_check()["ok"])
    page = _page(client, "late_fees")
    assert "Done" in page


# --- One step per setting ------------------------------------------------------------------


def test_every_rule_belongs_to_exactly_one_step():
    assigned = setup.assign_rules()
    keys = [spec.key for specs in assigned.values() for spec in specs]
    assert sorted(keys) == sorted(REGISTRY)
    # A key is claimed by at most one step, and every claim names a rule.
    for key in REGISTRY:
        claimed = [s.key for s in setup.STEPS if s.claims(key)]
        assert len(claimed) <= 1, (key, claimed)
    for step in setup.STEPS:
        for entry in step.keys:
            assert any(
                k == entry or (entry.endswith(".") and k.startswith(entry)) for k in REGISTRY
            ), (
                step.key,
                entry,
            )


def test_no_step_shows_a_setting_of_another_step(client, board, every_feature_on):
    assigned = {k: {s.key for s in v} for k, v in setup.assign_rules().items()}
    seen: dict[str, str] = {}
    for key in setup.KEYS:
        if key == "review":
            continue
        page = _page(client, key)
        shown = _rule_ids(page)
        assert shown <= assigned[key], (key, shown - assigned[key])
        for rule_key in shown:
            assert rule_key not in seen, (rule_key, seen.get(rule_key), key)
            seen[rule_key] = key
        # The community's details are edited on the first step only; the
        # security level on its own step only.
        assert ('name="legal_name"' in page) == (key == "community"), key
        assert ('name="level"' in page) == (key == "security"), key
    assert set(seen) == set(REGISTRY)


def test_a_feature_switch_is_on_the_features_step_and_at_most_one_other():
    """A topic step repeats its own switches beside its settings; no switch
    is on two topic steps."""
    owner: dict[str, str] = {}
    for step in setup.STEPS:
        for key in step.features:
            assert key not in owner, (key, owner.get(key), step.key)
            owner[key] = step.key


def test_the_late_fees_step_shows_only_late_fees(client, board):
    keys = [s.key for s in setup.visible_rules("late_fees")]
    assert keys == [
        "late_fee.grace_days",
        "late_fee.cents",
        "ledger.assessments_before_fees",
    ]
    page = _page(client, "late_fees")
    assert setup.BY_KEY["late_fees"].title == "Late fees"
    assert "1099" not in page
    assert "Invoice amount" not in page and "invoice approval" not in page.lower()
    assert "Delinquency notice" not in page


def test_the_monthly_charge_step_is_the_charge_only():
    assert [s.key for s in setup.visible_rules("charge")] == [
        "charge.term",
        "charge.everyday_term",  # D-EVERYDAY-TERM (owner 2026-12-18)
        "dues.monthly_cents",
        "dues.due_day",
        "dues.auto_post",
        "dues.prorate_first_month",  # D175 addendum (owner 2026-12-07)
    ]


def test_collections_take_the_notice_and_reminder_days():
    keys = {s.key for s in setup.visible_rules("collections")}
    assert {"collections.notice_days", "collections.courtesy_reminder_day"} <= keys
    assert {"golive.grace_start", "collections.refer_days"} <= keys


def test_the_vendors_step_has_the_1099_threshold(client, board):
    keys = {s.key for s in setup.visible_rules("vendors")}
    assert {"accounting.1099_threshold_cents", "tax.1099_misc_categories"} <= keys
    page = _page(client, "vendors")
    assert 'id="rule-accounting.1099_threshold_cents"' in page
    assert "Dues step" not in page


def test_the_invoice_approval_limit_sits_with_the_check_limit():
    keys = {s.key for s in setup.rules_for("books")}
    assert {"invoice.dual_approval_cents", "checks.two_signatures_cents"} <= keys
    # Anomaly checks, which flag invoices just under it, come later.
    assert setup.KEYS.index("books") < setup.KEYS.index("anomalies")


def test_every_cross_reference_names_a_step():
    titles = {s.title for s in setup.STEPS}
    for step in setup.STEPS:
        for name in re.findall(r"(?:the|on the) ([A-Z][A-Za-z ,]+?) step\b", step.intro):
            assert name in titles, (step.key, name)
    assert "Dues step" not in " ".join(s.intro for s in setup.STEPS)


def test_us_english_in_the_wizard_text():
    text = " ".join(s.title + " " + s.intro for s in setup.STEPS)
    for word in ("colour", "organis", "licence", "cheque", "neighbour", "favour", "centre"):
        assert word not in text.lower(), word


# --- Switched-off features are left out ----------------------------------------------------


def test_a_switched_off_features_step_is_left_out(client, board):
    features.set_feature("violations", False, actor=SYSTEM)
    assert "violations" not in setup.active_keys()
    page = _page(client, "arc")
    nav = page.split('data-testid="setup-step-list"', 1)[1].split("</nav>", 1)[0]
    assert _url("violations") not in nav
    # Next from Architectural review skips it.
    assert setup.neighbours("arc")[1] == "requests"
    # Opened directly, it says so and shows no settings.
    page = _page(client, "violations")
    assert 'data-testid="setup-step-off"' in page and not _rule_ids(page)
    # Not on the Review either.
    review = _page(client, "review")
    assert _url("violations") not in review


def test_progress_reaches_the_end_without_switched_off_steps(board):
    features.set_feature("violations", False, actor=SYSTEM)
    run = setup.start_run(actor=board)
    for key in setup.step_keys():
        setup.record_step(key, actor=board)
    assert "violations" not in setup.step_states(run)
    assert setup.steps_left(run) == 0
    assert setup.progress(run)["all"]["left"] == 0
    # Switched on again: its step is back, to do (reviewed when ready, B5).
    features.set_feature("violations", True, actor=SYSTEM)
    assert setup.progress(run)["all"]["left"] == 1
    assert "violations" in setup.step_keys()
    assert setup.steps_left(run) == 0


def test_settings_of_a_switched_off_feature_in_a_mixed_step_are_left_out(client, board):
    features.set_feature("overdue_interest", True, actor=SYSTEM)
    features.set_feature("capital_projects", False, actor=SYSTEM)
    keys = {s.key for s in setup.visible_rules("finance_options")}
    assert "interest.annual_rate_bp" in keys and "capital.second_approval_cents" not in keys
    page = _page(client, "finance_options")
    assert 'id="rule-interest.annual_rate_bp"' in page
    assert 'id="rule-capital.second_approval_cents"' not in page
    review = _page(client, "review")
    assert "Capital project or change order amount" not in review


def test_the_sysadmins_step_is_optional():
    assert setup.BY_KEY["monitoring"].optional
    assert "monitoring" not in setup.WORK_STEPS
    assert setup.KEYS[-2] == "monitoring"


# --- Examples are never values -------------------------------------------------------------


def test_saving_a_step_without_typing_saves_nothing(client, board):
    for key in ("charge", "late_fees", "collections", "vendors", "governance", "votes"):
        response = client.post(_url(key), {"action": "save", **_as_browser(_page(client, key))})
        assert response.status_code == 302, key
    assert not GoverningRule.objects.exists()


def test_no_example_or_default_is_a_prefilled_value(client, board):
    page = _page(client, "late_fees")
    for spec in setup.visible_rules("late_fees"):
        slug = spec.key.replace(".", "-")
        tag = re.search(rf'<input[^>]*name="{slug}__value"[^>]*>', page)
        if tag:
            assert 'value="' not in tag.group(0), spec.key
    assert "Default: " in page and "Use the default" in page


def test_use_the_default_records_it_on_purpose(client, board):
    response = client.post(
        _url("late_fees"),
        {"action": "save", "ledger-assessments_before_fees__use_default": "on"},
    )
    assert response.status_code == 302
    row = GoverningRule.objects.get(key="ledger.assessments_before_fees")
    assert row.value == REGISTRY["ledger.assessments_before_fees"].default
    assert GoverningRule.objects.count() == 1


# --- Which settings need a citation --------------------------------------------------------


def test_every_rule_group_is_governing_or_operational():
    groups = {spec.group for spec in REGISTRY.values()}
    assert not (GOVERNING_GROUPS & OPERATIONAL_GROUPS)
    assert groups == GOVERNING_GROUPS | OPERATIONAL_GROUPS
    for key in OPERATIONAL_KEYS:
        assert key in REGISTRY, key
        assert REGISTRY[key].group in GOVERNING_GROUPS, key
    for spec in REGISTRY.values():
        if spec.citation_required or spec.citation_required_for:
            assert spec.cited, spec.key
    assert REGISTRY["dues.monthly_cents"].cited
    assert REGISTRY["late_fee.cents"].cited
    assert not REGISTRY["monitoring.disk_full_warn_days"].cited
    assert not REGISTRY["anomaly.lookback_days"].cited


def test_an_operational_setting_asks_for_no_citation(client, board):
    page = _page(client, "anomalies")
    assert 'name="anomaly-lookback_days__value"' in page
    assert 'name="anomaly-lookback_days__citation"' not in page
    assert "no citation needed" in page
    page = _page(client, "late_fees")
    assert 'name="late_fee-cents__citation"' in page


def test_an_operational_setting_keeps_its_citation_and_is_not_flagged(client, board):
    services.set_rule(
        key="anomaly.lookback_days", value="30", citation="Board memo 3", actor=SYSTEM
    )
    services.set_rule(key="books.close_day", value="5", citation="", actor=SYSTEM)
    services.set_rule(key="late_fee.cents", value="2500", citation="", actor=SYSTEM)
    needing = {s.key for s in rules_needing_attention()}
    assert "books.close_day" not in needing and "anomaly.lookback_days" not in needing
    assert "late_fee.cents" in needing
    response = client.post(
        _url("anomalies"),
        {"action": "save", "anomaly-lookback_days__value": "45", **_switches("anomalies")},
    )
    assert response.status_code == 302
    row = GoverningRule.objects.get(key="anomaly.lookback_days")
    assert (row.value, row.citation) == ("45", "Board memo 3")
    review = _page(client, "review")
    block = review.split("Day of the month the automatic close starts", 1)[1][:300]
    assert "No citation" not in block


def test_help_is_one_line_with_the_rest_behind_more():
    from community.setup_views import _help_parts

    assert _help_parts("One. Two more. Three.") == ("One.", "Two more. Three.")
    assert _help_parts("Only one line") == ("Only one line", "")


# --- The review ----------------------------------------------------------------------------


def test_the_review_is_a_printable_summary_in_step_order(client, board):
    services.set_rule(key="late_fee.cents", value="2500", citation="Decl §6.3", actor=SYSTEM)
    services.set_rule(key="books.close_day", value="5", citation="Board memo 2", actor=SYSTEM)
    features.set_feature("violations", False, actor=SYSTEM)
    page = _page(client, "review")
    assert 'data-print data-testid="review-print">Print or save as PDF' in page
    attention = page.split('data-testid="review-attention"', 1)[1].split("</section>", 1)[0]
    assert re.search(r"Needs attention \(\d+\)", attention) and _url("charge") in attention
    places = [page.index(f'id="review-{k}"') for k in setup.active_keys() if k != "review"]
    assert places == sorted(places)
    # A governing setting shows its citation; an operational one does not.
    late = page.split('id="review-late_fees"', 1)[1].split("</section>", 1)[0]
    assert "Decl §6.3" in late
    books = page.split('id="review-books"', 1)[1].split("</section>", 1)[0]
    assert "Board memo 2" not in books
    assert 'class="muted">Not set</span>' in page
    # The parts not in use, once, at the end.
    unused = page.split('data-testid="review-not-in-use"', 1)[1].split("</section>", 1)[0]
    assert "Violations" in unused
    assert 'id="review-violations"' not in page
