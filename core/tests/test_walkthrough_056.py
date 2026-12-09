"""The 0.55.0 walkthrough findings fixed in 0.56.0.

WT-009 / WT-032: one Who can do what page (the old role-map address forwards).
WT-002 / WT-042: no link to a page the reader cannot open (Finance duties).
WT-004: the Surveys tile follows the surveys feature. WT-012: a sysadmin's
daily pages in the menu. WT-016 / WT-037: the invoice walk finds the plain
"Approve" button. WT-020: a hub tile's count stays on its title line. WT-021:
My account says when online payments are off. WT-027: the dashboard shows the
next two setup steps. WT-029: a checkbox alone in a cell has a 44 px tap
area. WT-035: a former owner's dashboard says how to reach the association.
WT-041 / WALK-4049: the walkthrough reaches every page type and counts only
real duplicate labels."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features, navigation

pytestmark = pytest.mark.django_db
ROOT = Path(__file__).resolve().parents[2]


def _labels(client, user) -> list[str]:
    client.force_login(user)
    nav = client.get(reverse("home")).context["nav"]
    return [i["label"] for s in nav["sections"] for i in s["items"]]


def test_one_who_can_do_what_page_and_the_old_address_forwards(client):
    client.force_login(make_member(board=True))
    old = client.get(reverse("role_map") + "?role=auditor")
    assert old.status_code == 302
    assert old["Location"] == reverse("who_can_do_what") + "?role=auditor"
    page = client.get(reverse("who_can_do_what")).content.decode()
    assert "<h1>Who can do what</h1>" in page and "Approve a vendor invoice" in page
    simple = client.get(reverse("who_can_do_what"), {"view": "simple"}).content.decode()
    assert "Approve a vendor invoice" not in simple and 'name="view" value="simple"' in simple
    client.force_login(make_member(lots=[LotFactory()]))
    owner = client.get(reverse("who_can_do_what")).content.decode()
    assert "Approve a vendor invoice" not in owner and "?view=simple" not in owner


def test_the_signers_page_links_duties_only_for_those_who_can_open_it(client):
    client.force_login(make_member(roles=[Role.MANAGER]))
    page = client.get(reverse("bank_signers")).content.decode()
    assert reverse("finance_duties") not in page
    assert client.get(reverse("finance_duties")).status_code == 403
    client.force_login(make_member(board=True))
    assert reverse("finance_duties") in client.get(reverse("bank_signers")).content.decode()


def test_the_surveys_tile_follows_the_surveys_feature(rf):
    board = make_member(board=True)
    rows = {r[1] for r in navigation.SECTION_HUBS["publish_hub"][2]}
    assert "voting_manage?type=surveys" in rows
    assert navigation.QUERY_FEATURES == {"voting_manage?type=surveys": "surveys"}
    request = rf.get("/")
    request.user = board
    groups = frozenset({"board"})
    shown = {r[1] for r in navigation._section_pages(request, "publish_hub", groups)}
    if features.enabled("surveys"):
        assert "voting_manage?type=surveys" in shown
    features.set_feature("surveys", False, actor=board)
    request = rf.get("/")
    request.user = board
    shown = {r[1] for r in navigation._section_pages(request, "publish_hub", groups)}
    assert "voting_manage?type=surveys" not in shown


def test_a_sysadmin_has_keys_and_incidents_in_the_menu_and_the_board_does_not(client):
    sysadmin = _labels(client, make_member(roles=[Role.SYSADMIN]))
    assert "Keys and connections" in sysadmin and "Incidents" in sysadmin
    board = _labels(client, make_member(board=True))
    assert "Keys and connections" not in board and "Incidents" not in board


def test_my_account_says_when_online_payments_are_off(client, monkeypatch):
    from core.policy import SYSTEM
    from ledger import services as ledger_services
    from ledger import views as ledger_views

    lot = LotFactory()
    owner = make_member(lots=[lot])
    monkeypatch.setattr(ledger_views, "online_payments_enabled", lambda request=None: False)
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=4600, description="Test", actor=SYSTEM
    )
    client.force_login(owner)
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="online-off-note"' in page
    assert "Online payments are not turned on here, so pay by check." in page


def test_the_dashboard_shows_the_next_setup_step():
    from community.checklist import Checklist, Step

    def step(n, done=False):
        return Step(key=f"s{n}", title=f"Step {n}", detail="", done=done, url="/", link_label="Go")

    c = Checklist(steps=[step(1, True), step(2), step(3), step(4), step(5)])
    assert [s.key for s in c.next_two] == ["s2", "s3"] and c.more_waiting == 2
    # 0.57.0 (D162, the approved mockup): the dashboard card is one line, "Next:
    # <step>" and Continue (See all steps opens the rest).
    tpl = (ROOT / "templates/partials/dash_checklist.html").read_text()
    assert "Next: {{ nxt.title }}" in tpl and "checklist.waiting.0" in tpl
    include = (ROOT / "templates/community/_checklist.html").read_text()
    assert 'data-testid="checklist-more"' in include


def test_a_lone_checkbox_in_a_cell_has_a_44px_tap_area():
    css = (ROOT / "static/css/site.css").read_text()
    assert "label.tap-check { display: inline-flex;" in css and "min-height: 44px" in css
    for name in ("templates/ledger/writeoff_new.html", "templates/ledger/bank_import_review.html"):
        assert '<label class="tap-check"><input type="checkbox"' in (ROOT / name).read_text()


def test_hub_tile_counts_stay_on_the_title_line():
    css = (ROOT / "static/css/site.css").read_text()
    assert ".tiles .tile strong > .badge-count { flex: none; margin-left: auto;" in css


def test_a_former_owners_dashboard_says_how_to_reach_the_association(client):
    from core.tests.test_nav_streamline import _former_owner

    client.force_login(_former_owner())
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="former-owner-contact"' in page


def test_the_walkthrough_reaches_every_page_type_and_counts_real_duplicates():
    js = (ROOT / "regression/walkthrough.js").read_text()
    assert "process.env.WALK_MAX_PAGES || 1000" in js
    assert "menuTimes > 1 || dests(v).size > 1" in js
    effort = (ROOT / "regression/effort.js").read_text()
    # 0.88.0 (polish): the invoice's button reads "Approve $180.00".
    assert "name: /^Approve( \\$[\\d,.]+| for the board)?$/" in effort
