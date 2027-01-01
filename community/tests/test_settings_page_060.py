"""Community settings redesigned (owner 2026-12-02, "this page is a disaster"):
one info line, a summary bar whose counts are filters, Find a setting, each
rule as one row (value, citation, source tag) with its form in an Edit panel,
and a waiting loosening (0.60, core.rule_guard) on its rule's row with Agree
and Cancel. URLs, field names and POST targets are unchanged."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from community import services as community
from community.models import Role
from community.rules import REGISTRY, rule, rules_needing_attention
from community.setup import open_rules
from community.tests.factories import LotFactory, make_member
from core import delayed

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These scenarios walk the two-person path of "approval_rules.loosen"; the owner's
    starting values (D181 addendum) are walked in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "approval_rules.loosen")


URL = "community_settings"
LIMIT = "invoice.dual_approval_cents"
JS = (Path(settings.BASE_DIR) / "static" / "js" / "app.js").read_text(encoding="utf-8")


@pytest.fixture
def b1():
    return make_member(board=True)


@pytest.fixture
def b2():
    return make_member(board=True)


def _page(client, user, query: str = "") -> str:
    client.force_login(user)
    response = client.get(reverse(URL) + query)
    assert response.status_code == 200
    return response.content.decode()


def _row(html: str, key: str) -> str:
    return html.split(f'id="rule-{key}"', 1)[1].split('<li class="rule', 1)[0]


def test_one_info_line_and_no_stacked_alerts(client, b1):
    html = _page(client, b1)
    assert 'data-testid="security-level-note"' in html
    assert 'class="small settings-context"' in html and 'href="#pa-law-about"' in html
    assert 'id="pa-law-about"' in html  # the PA law disclaimer, once, at the foot
    assert 'class="alert' not in html.split('class="crumbs"', 1)[1]
    assert "Show the list" not in html


def test_summary_bar_counts_are_filters(client, b1):
    html = _page(client, b1)
    bar = html.split('data-testid="attention-summary"', 1)[1].split("</nav>", 1)[0]
    attention = len(open_rules())
    assert f"{attention} need a value or citation" in bar
    assert "use PA law fallback" in bar and "differ from the security level's preset" in bar
    assert f"All {len(REGISTRY)}" in bar
    assert 'href="?show=attention"' in bar and 'href="?show=pa_law"' in bar
    assert 'href="?show=preset"' in bar
    assert "change waiting" not in bar  # shown only when one waits

    only = _page(client, b1, "?show=attention")
    assert only.count('<li class="rule') == attention
    assert 'id="sec-association"' not in only  # a filter shows rules only
    assert 'data-testid="filter-line"' in only
    # Every section the filter leaves is open.
    assert not re.search(r'<details class="card rules collapsible" id="sec-\d+">', only)

    law = _page(client, b1, "?show=pa_law")
    assert law.count('<li class="rule') >= 1 and "PA law fallback</span>" in law
    # An unknown filter shows everything.
    assert _page(client, b1, "?show=nope").count('<li class="rule') == len(REGISTRY)


def test_each_rule_is_a_row_with_value_source_and_one_edit_panel(client, b1):
    community.set_rule(key="late_fee.cents", value="600", citation="Policy 4 (demo)", actor=b1)
    html = _page(client, b1)
    assert html.count('<li class="rule') == len(REGISTRY)
    assert html.count('class="rule-edit"') == len(REGISTRY)
    assert html.count('class="rule-form inline-form"') == len(REGISTRY)
    row = _row(html, "late_fee.cents")
    assert "<strong>$6.00</strong> · Policy 4 (demo)" in row
    assert "tone-success rule-source" in row and ">Recorded<" in row
    assert 'class="when-closed">Edit<' in row
    # The form inside the panel: the same target and field names as before.
    assert f'action="{reverse("community_rule_save")}"' in row
    for name in ('name="key" value="late_fee.cents"', 'name="value"', 'name="citation"'):
        assert name in row
    # The guidance moved into the panel.
    assert "<dt>Usually set in</dt>" in row and "<dt>PA law</dt>" in row
    # A rule with no value says so and offers Set.
    missing = [s.key for s in rules_needing_attention() if rule(s.key) is None]
    if missing:
        unset = _row(html, missing[0])
        assert "Not set" in unset and ">Needs attention<" in unset
        assert 'class="when-closed">Set<' in unset


def test_preset_tag_and_differs_filter(client, b1):
    html = _page(client, b1)
    assert "Preset for Medium" in html or "Needs attention" in _row(html, LIMIT)
    community.set_rule(key=LIMIT, value="100000", citation="R1 (demo)", actor=b1)
    html = _page(client, b1, "?show=preset")
    row = _row(html, LIMIT)
    assert 'data-testid="preset-differs"' in row and "differs from the Medium preset" in row
    assert html.count('<li class="rule') == 1


def test_waiting_loosening_shows_on_its_row_with_agree_and_cancel(client, b1, b2):
    from core import approval_rules

    action = community.set_rule(key=LIMIT, value="400000", citation="R1 (demo)", actor=b1)
    # D181: an approval amount loosens as an approval rule (a second board
    # member, then the notice), shown on its row all the same.
    assert action.kind == approval_rules.LOOSEN_KIND
    mine = _row(_page(client, b1), LIMIT)
    assert 'data-testid="rule-waiting"' in mine
    assert "Change waiting: <strong>$4,000.00</strong>" in mine
    cancel = reverse("delayed_action", args=[action.pk, "cancel"])
    agree = reverse("delayed_action", args=[action.pk, "agree"])
    assert cancel in mine
    assert agree not in mine  # never the proposer's own
    html = _page(client, b2)
    assert "1 change waiting" in html.split('data-testid="attention-summary"')[1].split("</nav>")[0]
    assert _page(client, b2, "?show=waiting").count('<li class="rule') == 1
    client.post(cancel)
    assert not delayed.open_actions(approval_rules.LOOSEN_KIND)
    assert 'data-testid="rule-waiting"' not in _page(client, b2)


def test_at_high_another_board_member_sees_agree(client, b1, b2, high_security_level):
    action = community.set_rule(key=LIMIT, value="900000", citation="R1 (demo)", actor=b1)
    agree = reverse("delayed_action", args=[action.pk, "agree"])
    assert agree not in _row(_page(client, b1), LIMIT)
    assert agree in _row(_page(client, b2), LIMIT)


def test_loosening_proposed_from_the_page_returns_to_its_row(client, b1):
    import time

    make_member(board=True)  # two board members: not the sole board member (D177)
    client.force_login(b1)
    # Proposing a loosening asks a fresh check (0.60.0 review, D168 addendum).
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()
    response = client.post(
        reverse("community_rule_save"), {"key": LIMIT, "value": "4000", "citation": "R1"}
    )
    assert response.status_code == 302 and response["Location"].endswith(f"#rule-{LIMIT}")
    assert rule(LIMIT) == 250_000  # waits (unchanged 0.60 behaviour)


def test_manager_reads_rows_without_forms_or_waiting_buttons(client, b1):
    action = community.set_rule(key=LIMIT, value="400000", citation="R1 (demo)", actor=b1)
    html = _page(client, make_member(roles=[Role.MANAGER]))
    assert "rule-form" not in html and 'class="when-closed">Details<' in html
    row = _row(html, LIMIT)
    assert "Change waiting" in row
    assert reverse("delayed_action", args=[action.pk, "cancel"]) not in row


def test_owners_and_arc_reviewers_cannot_open_the_page(client):
    for user in (make_member(lots=[LotFactory()]), make_member(roles=[Role.ARC_REVIEWER])):
        client.force_login(user)
        assert client.get(reverse(URL)).status_code in (403, 404)
        assert client.get(reverse(URL) + "?show=waiting").status_code in (403, 404)


def test_find_a_setting_and_wizard_anchors(client, b1):
    html = _page(client, b1)
    assert "data-rule-search-box hidden" in html  # without scripts: every rule listed
    assert f'data-search="{REGISTRY["late_fee.cents"].label.lower()}' in html or (
        'data-search="' in _row(html, "late_fee.cents")
    )
    assert "[data-rule-search]" in JS and "details.rule-edit" in JS
    # A #rule-<key> link (setup wizard, ledger) still lands on the row.
    for key in ("dues.auto_post", "dues.monthly_cents", LIMIT):
        assert f'id="rule-{key}"' in html
