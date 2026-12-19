"""The walkthrough's layout failures (full check 2026-12-17, roadmap "walkthrough's layout
failures"), each reproduced with the walk's own rules (regression/layout_rules.js) on the
demo site and fixed:

* Home neighbors: street addresses were cut off in four narrow columns; left over right
  now share one wide column, each with a visible label.
* Setup, Resale: free text (the officers' Bylaws provision) was cut off in a short box;
  free-text settings take the whole row like a list of choices. On the way: a setting's
  "Default: ..." note and its "Use the default" box overlapped (two loose items in the
  row's last track); they now share one wrapper.
* Payment plan: a long label wrapped and put its box 22 px out of line with the note's.
* Accounting, 1099s: Show and CSV wrapped onto two ragged lines; they stay together.
* ARC request, side column: a waiting step's long name ("All acknowledgments in:
  submitted") spilled out of its card; it wraps.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db

ROOT = Path(settings.BASE_DIR)
CSS = (ROOT / "static/css/site.css").read_text()


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    LotFactory(street_address="153 Imaginary Orchard Way")
    client.force_login(user)
    return user


def test_neighbors_put_left_and_right_in_one_wide_column(client, board):
    html = client.get(reverse("arc_neighbors")).content.decode()
    table = html.split('class="stack-sm neighbors"', 1)[1].split("</table>", 1)[0]
    head = table.split("</thead>", 1)[0]
    assert head.count("<th>") == 3 and "Left and right neighbors" in head
    row = table.split("<tbody>", 1)[1].split("</tr>", 1)[0]
    assert ">Left</label>" in row and ">Right</label>" in row
    assert "table.neighbors > thead > tr > :nth-child(2) { width: 38%; }" in CSS


def test_free_text_settings_take_the_whole_row(client, board):
    from community.rules import REGISTRY

    page = client.get(reverse("setup_step", args=["resale"])).content.decode()
    row = page.split('id="rule-resale.cert.officer_authority"', 1)[1].split(">", 1)[0]
    assert "data-wide" in row
    by_key = REGISTRY
    assert by_key["resale.cert.officer_authority"].wide
    assert not by_key["resale.capital_contribution_cents"].wide  # a number keeps its column
    assert not by_key["resale.cert.timeshare"].wide  # a choice keeps its column


def test_the_default_note_and_its_box_share_one_wrapper(client, board):
    page = client.get(reverse("setup_step", args=["resale"])).content.decode()
    row = page.split('id="rule-resale.capital_contribution_fund"', 1)[1].split(
        'class="setup-row-citation"', 1
    )[0]
    # 0.142.0 fixed the same overlap with one wrapper (setup-default-box).
    rest = row.split('<div class="setup-default-box">', 1)[1]
    assert rest.index("setup-default") < rest.index("setup-use-default") < rest.index("</div>")


def test_the_payment_plan_schedule_label_fits_one_line():
    from ledger.finance_gaps_views import PlanForm

    field = PlanForm.base_fields["schedule"]
    assert field.label == "Or your own schedule"
    assert "One installment per line" in field.help_text


def test_the_1099_show_and_csv_buttons_stay_together():
    html = (ROOT / "templates/ledger/accounting.html").read_text()
    assert '<span class="actions-row"><button type="submit" class="secondary">Show</button>' in html


def test_a_waiting_steps_long_name_wraps_in_its_card():
    assert ".wf-action.is-blocked button { white-space: normal;" in CSS
