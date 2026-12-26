"""The board's pages on a phone (0.206.0): every board page was opened at 320 and 390 px wide,
light and dark, and with text at twice the size. What was wrong, and stays fixed:

* My items: the text of an item was squeezed beside its button; the button is under it.
* The Board Mode line: the switch lay over the words "Board Mode"; both keep to their half.
* Reports: a table of up to ten columns scrolled sideways, away from the address or name each
  figure belongs to; a phone shows a card per row, each figure with its column's name.
* Live meeting: the item being discussed and the chair's Next button come before the agenda.
* A sentence in a label that never wraps made the page wider than the phone.
* Two forms (a new person, a new committee) came back empty after a mistake.
* Two forms on one page used the same box ids, so a screen reader read out no name for the
  second form's boxes.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.models import Lot
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import services as ledger

pytestmark = pytest.mark.django_db

CSS = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()


class _Boxes(HTMLParser):
    """The ids of a page, and its boxes without a name."""

    def __init__(self, html: str):
        super().__init__()
        self.ids: list[str] = []
        self.labels: set[str] = set()
        self.boxes: list[dict] = []
        self.inside = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag == "label":
            self.inside += 1
            if attrs.get("for"):
                self.labels.add(attrs["for"])
        if tag in ("input", "select", "textarea") and attrs.get("type") not in ("hidden", "submit"):
            named = self.inside or attrs.get("aria-label") or attrs.get("aria-labelledby")
            self.boxes.append({**attrs, "named": bool(named)})

    def handle_endtag(self, tag):
        if tag == "label":
            self.inside -= 1

    @property
    def twice(self) -> list[str]:
        return [i for i, n in Counter(self.ids).items() if n > 1]

    @property
    def unnamed(self) -> list[str]:
        return [
            b.get("name", "")
            for b in self.boxes
            if not b["named"] and b.get("id") not in self.labels
        ]


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


def _pages(board) -> dict[str, str]:
    from documents import renewals

    lot = LotFactory(street_address="2 Beta Way")
    other = make_member(board=True, lots=[lot])
    today = timezone.localdate()
    policy = renewals.record_policy(
        actor=board,
        kind="general_liability",
        carrier="Example Mutual (test)",
        policy_number="GL-1",
        coverage_cents=100_000_000,
        starts_on=today - timedelta(days=10),
        ends_on=today + timedelta(days=355),
    )
    return {
        "person": reverse("person_detail", args=[other.person.pk]),
        "home account": reverse("lot_ledger", args=[lot.pk]),
        "my profile": reverse("my_profile"),
        "policy": reverse("renewal_policy", args=[policy.pk]),
    }


@pytest.mark.parametrize("name", ["person", "home account", "my profile", "policy"])
def test_every_box_has_a_name_of_its_own(client, board, name):
    response = client.get(_pages(board)[name])
    assert response.status_code == 200
    page = _Boxes(response.content.decode())
    assert page.boxes
    assert not page.twice, "the same id twice: a label reaches only the first box"
    assert not page.unnamed


def test_a_report_shows_each_figure_with_its_columns_name(client, board):
    lot = Lot.objects.unscoped("test").get(street_address="1 Alpha Way")
    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=2500, description="A test charge", actor=SYSTEM
    )
    html = client.get(reverse("report_run", args=["ar_aging"])).content.decode()
    table = html.split('<table class="dense stack-sm">', 1)[1].split("</table>", 1)[0]
    row = table.split("<tbody>", 1)[1].split("</tr>", 1)[0]
    assert '<td class="cell-title">1 Alpha Way</td>' in row
    heads = re.findall(r"<th>(.*?)</th>", table)
    assert re.findall(r'data-label="(.*?)"', row) == heads[1:]
    # The scrolling box of a wide report can be reached with the keyboard.
    assert 'class="table-wrap" tabindex="0" role="region"' in html


def test_each_reports_download_says_which_report(client, board):
    html = client.get(reverse("reports")).content.decode()
    links = re.findall(r'<a class="btn secondary small" href="[^"]*format=csv">.*?</a>', html, re.S)
    assert len(links) > 5
    names = [re.search(r'class="sr-only">CSV: (.+?)</span>', link).group(1) for link in links]
    assert len(set(names)) == len(names)


def test_an_items_button_is_under_its_text_on_a_phone():
    phone = CSS.split("/* Phones (0.206.0).", 1)[1].split("\n}\n", 1)[0]
    assert ".list > li.todo:has(> .todo-action) { flex-wrap: wrap; }" in phone
    # At about double text a label may take two lines; the later "never wraps" rules lose.
    large = CSS.split("@media (max-width: 17rem) {", 1)[1].split("\n}\n", 1)[0]
    labels = ":root :is(.status, .badge, .btn, button, .value, .nowrap)"
    assert labels + " { white-space: normal;" in large


def test_a_private_items_label_is_short_wherever_it_shows():
    folder = Path(settings.BASE_DIR) / "templates/governance"
    for name in ("agenda/item.html", "meeting/_workspace.html"):
        text = (folder / name).read_text()
        assert "Private: executive session</span>" in text and "session (" not in text


def test_the_mode_line_never_lies_over_its_switch():
    assert ".board-chip form { margin: 0; flex: 0 1 auto; min-width: 0; }" in CSS
    button = CSS.split(".board-chip button.link {", 1)[1].split("}", 1)[0]
    assert "white-space: normal" in button


@pytest.mark.parametrize(
    ("page", "typed"),
    [
        ("people", {"display_name": "Casey Example", "email": "not an address"}),
        ("committees_manage", {"name": "", "purpose": "Plan the summer picnic"}),
    ],
)
def test_a_form_that_is_not_saved_keeps_what_was_typed(client, board, page, typed):
    html = client.post(reverse(page), typed).content.decode()
    for value in filter(None, typed.values()):
        assert value in html.split("<main", 1)[1]
