"""Shorter long pages on a phone (0.54.0, walkthrough 0.53.0 WT-022, WT-023,
WT-024, WT-027). Each page folds or pages what it lists without dropping
anything: My items by kind, People 25 a page with the search kept, the
Community setup review (what needs attention first, the rest under
"Done (N)") and its long steps (one summary line per settings group),
Interest, the Reserve plan and the Role map. Anomaly checks (WT-021) are
tested in ledger/tests/test_anomalies.py."""

from __future__ import annotations

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from community import setup
from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import my_items
from core.my_items import Item

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    return {
        "board": make_member(board=True, lots=[LotFactory(street_address="1 Long Way")]),
        "owner": make_member(lots=[LotFactory(street_address="2 Long Way")]),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


def _get(client, user, url):
    client.force_login(user)
    return client.get(url)


def _html(client, user, url):
    response = _get(client, user, url)
    assert response.status_code == 200, url
    return response.content.decode()


def _tables_ok(html):
    """Every table stacks on a phone or opts out with data-wide."""
    for tag in re.findall(r"<table[^>]*>", html):
        assert "stack-sm" in tag or "data-wide" in tag, tag


# --- My items by kind (WT-027) ---------------------------------------------------------------


def _items(monkeypatch):
    today = timezone.localdate()
    late = today - datetime.timedelta(days=3)
    soon = today + datetime.timedelta(days=1)
    items = [
        Item("Invoices", "Approve invoice A", "x", "/i/a/"),
        Item("Invoices", "Approve invoice B", "x", "/i/b/", due=late),
        Item("Owner requests", "Request one", "x", "/r/1/"),
        Item("Records requests", "Records request two", "x", "/r/2/", due=soon),
        Item("Renewals", "Renew insurance", "x", "/n/1/", due=late),
        Item("Voting", "Close the vote", "x", "/v/1/"),
        Item("Board agenda", "Decide the item", "x", "/d/1/"),
        Item("Tasks", "A task", "x", "/t/1/"),
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))
    return items


def test_my_items_grouped_by_kind_in_order_with_counts(client, w, monkeypatch):
    items = _items(monkeypatch)
    html = _html(client, w["manager"], reverse("my_items"))
    kinds = re.findall(r'data-testid="my-items-group" data-kind="([A-Za-z]+)"', html)
    assert kinds == ["Decisions", "Approvals", "Requests", "Renewals", "Votes", "Other"]
    # Nothing disappears: every item is on the page.
    assert all(i.title in html for i in items)
    # Overdue is a small chip, not a sentence; groups with overdue items start open.
    assert html.count('<span class="badge tone-danger">Overdue</span>') == 2
    assert re.search(r'id="kind-all-approvals" data-testid="my-items-group"[^>]*open', html)
    # A short page (12 items or fewer) opens every group (owner, 2026-12-02).
    assert re.search(
        r'id="kind-all-requests" data-testid="my-items-group"[^>]*"Requests" open>', html
    )


def test_my_items_most_urgent_first_within_a_group(w):
    from core.my_items_views import _groups

    today = timezone.localdate()
    items = [
        Item("Owner requests", "later", "x", "/a/"),
        Item("Work orders", "due soon", "x", "/b/", due=today + datetime.timedelta(days=2)),
        Item("Records requests", "legal", "x", "/c/"),
        Item("Owner requests", "late", "x", "/d/", due=today - datetime.timedelta(days=1)),
    ]
    part = {"key": "all", "items": items, "counts": my_items.counts(items)}
    (group,) = _groups(part)
    assert group["kind"] == "Requests" and group["count"] == 4 and group["overdue"] == 1
    assert [i.title for i in group["shown"] + group["rest"]] == [
        "late",
        "legal",
        "due soon",
        "later",
    ]
    assert "area-all-owner-requests" in group["area_ids"]


def test_my_items_same_items_for_each_role(client, w):
    """Grouping changes no one's items: the page lists exactly items_for()."""
    for who in ("board", "manager"):
        expected = my_items.items_for(w[who])
        # b067: one side at a time by default; "Both" lists every item.
        html = _html(client, w[who], reverse("my_items") + "?side=all")
        for item in expected:
            if item.area != "Setup":
                assert item.title.replace("'", "&#x27;") in html or item.title in html
    assert _get(client, w["owner"], reverse("my_items")).status_code in (302, 403)


# --- People: 25 a page, search kept (WT-023) --------------------------------------------------


def _names(html):
    body = html[html.index("<tbody>") : html.index("</tbody>")]
    return re.findall(r'href="/board/people/\d+/">([^<]+)</a>', body)


def test_people_pages_of_25_with_search_and_role_chips(client, w):
    from community.views import PEOPLE_PAGE_SIZE

    for n in range(30):
        PersonFactory(display_name=f"Paged Person {n:02d}")
    url = reverse("people")
    page1 = _html(client, w["board"], url)
    assert len(_names(page1)) == PEOPLE_PAGE_SIZE == 25
    assert 'data-testid="people-search"' in page1 and "sticky-search" in page1
    assert 'data-testid="people-role-filter"' in page1 and "Page 1 of 2" in page1
    page2 = _html(client, w["board"], url + "?page=2")
    everyone = set(_names(page1)) | set(_names(page2))
    # Nothing previously listed disappears: both pages together are everyone.
    assert {f"Paged Person {n:02d}" for n in range(30)} <= everyone
    # Search is server-side and pages too; the pager keeps the search.
    found = _html(client, w["board"], url + "?q=Paged+Person+0")
    assert set(_names(found)) == {f"Paged Person {n:02d}" for n in range(10)}
    assert "Page 1 of" not in found
    many = _html(client, w["board"], url + "?q=Paged")
    assert "q=Paged&amp;page=2" in many
    # Role chips still filter (0.53.0).
    staff = _html(client, w["board"], url + "?role=staff")
    assert _names(staff) and not [n for n in _names(staff) if "Paged" in n]


def test_people_access_unchanged(client, w):
    url = reverse("people")
    assert _get(client, w["board"], url).status_code == 200
    for who in ("owner", "manager", "auditor"):
        assert _get(client, w[who], url + "?page=2").status_code == 403, who


# --- Community setup: the review and the long steps (WT-022) -----------------------------------


def test_setup_review_lists_attention_first_and_folds_done(client, w):
    from community.setup_views import _is_problem

    html = _html(client, w["board"], reverse("setup_step", args=["review"]))
    attention = html.index('id="review-attention"') if 'id="review-attention"' in html else -1
    assert attention >= 0  # nothing is finished in a fresh database
    for key in setup.active_keys():
        if key == "review":
            continue
        # Every step that is part of setup keeps its section and its Change
        # link (a switched-off feature's step is left out, owner 2026-12-02).
        assert f'id="review-{key}"' in html, key
        assert reverse("setup_step", args=[key]) in html
    assert _is_problem("Missing") and not _is_problem("Default") and not _is_problem("")


def test_setup_review_lists_every_step_in_order_after_the_attention_list(rf, w, monkeypatch):
    """Owner 2026-12-02: a short "Needs attention" list first, each item a
    link to its step; then every step that is part of setup, in order, as one
    card with its Change link (the "Done" fold of WT-022 is gone)."""
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.contrib.sessions.backends.db import SessionStore

    from community import setup_views

    real = setup_views._review_rows

    def rows(request):
        out = real(request)
        for sec in out:
            for line in sec["lines"]:
                line["flag"] = "Default" if line["flag"] else ""
        return out

    monkeypatch.setattr(setup_views, "_review_rows", rows)
    request = rf.get(reverse("setup_step", args=["review"]))
    request.user = w["board"]
    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    work = [k for k in setup.active_keys() if k != "review"]
    states = dict.fromkeys(work, "completed")
    states[work[0]] = "skipped"
    review = next(s for s in setup.STEPS if s.kind == setup.REVIEW)
    html = setup_views._review(request, review, None, states).content.decode()
    attention = html.split('data-testid="review-attention"', 1)[1].split("</section>", 1)[0]
    assert "Needs attention (1)" in attention and "</a>: skipped" in attention
    assert reverse("setup_step", args=[work[0]]) in attention
    places = [html.index(f'id="review-{k}"') for k in work]
    assert places == sorted(places)
    assert "Done (" not in html


@pytest.mark.parametrize("key", ["governance", "records", "books"])
def test_long_setup_steps_fold_each_group_and_keep_every_setting(client, w, key):
    if key not in setup.KEYS:
        pytest.skip(f"no {key} step")
    from community.setup_views import _slug

    html = _html(client, w["board"], reverse("setup_step", args=[key]))
    specs = setup.assign_rules().get(key, [])
    for spec in specs:
        assert f'name="{_slug(spec.key)}__value"' in html, spec.key
    groups = re.findall(r'<details class="card setup-group collapsible setup-fold"[^>]*>', html)
    if specs:
        assert groups
        assert html.count('<span class="summary-edit">Change</span>') >= len(groups)
    # The step's Save and next stays in the sticky bar.
    assert '<div class="setup-actions">' in html and "Save and next" in html


def test_a_group_needing_a_value_starts_open(w):
    from community.setup_views import _fold_group

    class Field:
        errors = []

    class Form:
        is_bound = False

    def rule(attention):
        spec = type("S", (), {"shown_label": "A rule"})()
        return {
            "spec": spec,
            "value": Field(),
            "citation": Field(),
            "needs_attention": attention,
            "proposal": None,
            "current": "$5.00",
        }

    calm = {"rules": [rule(False) for _ in range(5)]}
    _fold_group(Form(), calm)
    assert not calm["open"] and calm["summary"].endswith("2 more")
    assert calm["summary"].startswith("A rule: $5.00")
    flagged = {"rules": [rule(False), rule(True)]}
    _fold_group(Form(), flagged)
    assert flagged["open"] and flagged["attention"] == 1


def test_features_step_folds_on_and_off_and_lists_every_feature(client, w):
    from core import features

    html = _html(client, w["board"], reverse("setup_step", args=["features"]))
    for f in features.FEATURES:
        assert f'name="feature__{f.key}"' in html, f.key
    groups = re.findall(r'data-testid="setup-features-group"', html)
    assert 1 <= len(groups) <= 2
    assert "Switched on" in html or "Switched off" in html


def test_features_step_counts_every_switch_not_only_its_own_group(client, w):
    """Owner 2026-12-29: "58 of 58 on" while five were off; it says "58 of 63 on"."""
    from core import features
    from core.policy import SYSTEM

    features.set_feature(features.FEATURES[0].key, False, actor=SYSTEM)
    html = _html(client, w["board"], reverse("setup_step", args=["features"]))
    total = len(features.FEATURES)
    on = sum(1 for f in features.FEATURES if features.states().get(f.key, f.default))
    assert 0 < on < total
    heads = re.findall(r'<h2>(Switched \w+)</h2><span class="badge">([^<]*)</span>', html)
    assert heads == [
        ("Switched on", f"{on} of {total} on"),
        ("Switched off", f"{total - on} of {total} off"),
    ]


def test_setup_pages_access_unchanged(client, w):
    for who in ("owner", "manager", "auditor"):
        r = _get(client, w[who], reverse("setup_step", args=["review"]))
        assert r.status_code in (403, 404), who


# --- Interest, Reserve plan, Role map (WT-024) ------------------------------------------------


def test_interest_and_reserves_tables_stack_and_later_ones_fold(client, w):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("overdue_interest", True, actor=SYSTEM)
    html = _html(client, w["board"], reverse("interest"))
    _tables_ok(html)
    assert not re.search(r'class="card fold-group" id="posted-[0-9-]+" open', html)
    html = _html(client, w["board"], reverse("reserve_plan"))
    _tables_ok(html)
    assert "<h2>Components</h2>" in html and 'id="all-years"' in html


def test_reserve_later_tables_fold_with_totals(client, w):
    from ledger.models import ReserveComponent

    ReserveComponent.objects.create(
        name="Pond liner",
        replacement_cost_cents=1_000_000,
        useful_life_years=10,
        remaining_life_years=2,
        remaining_life_as_of=timezone.localdate().year,
        active=True,
    )
    html = _html(client, w["board"], reverse("reserve_plan"))
    _tables_ok(html)
    panel = re.search(r'data-testid="reserve-key-years"><summary>([^<]+)</summary>', html)
    assert panel and "Years that matter" in panel.group(1) and "in replacements" in panel.group(1)
    assert "Pond liner" in html


def test_role_map_one_folded_section_per_role(client, w):
    from core import role_map

    # 0.68.0 (WD-BOARD-018): the page opens on your own role; ?role=all shows every role.
    own = _html(client, w["board"], reverse("who_can_do_what"))
    assert re.findall(r'data-testid="rm-role-section" data-role="([a-z_]+)" open', own) == ["board"]
    html = _html(client, w["board"], reverse("who_can_do_what") + "?role=all")
    _tables_ok(html)
    sections = re.findall(r'data-testid="rm-role-section" data-role="([a-z_]+)"( open)?', html)
    columns = [c.key for c in role_map.build(thresholds={})["columns"]]
    assert [s[0] for s in sections] == columns
    # Only one of the viewer's own roles (an owner on the board) starts open.
    opened = [s[0] for s in sections if s[1]]
    assert len(opened) == 1 and opened[0] in ("owner", "board")
    assert 'data-testid="rm-extra-rules"' in html and "grant nothing extra" in html
    # A role filter keeps just that role, open.
    html = _html(client, w["board"], reverse("who_can_do_what") + "?role=auditor")
    assert re.findall(r'data-testid="rm-role-section" data-role="([a-z_]+)" open', html) == [
        "auditor"
    ]


def test_role_map_and_finance_pages_access_unchanged(client, w):
    owner_page = _get(client, w["owner"], reverse("who_can_do_what"))
    assert owner_page.status_code == 200 and b"Approve a vendor invoice" not in owner_page.content
    assert _get(client, w["auditor"], reverse("who_can_do_what")).status_code == 200
    assert _get(client, w["owner"], reverse("reserve_plan")).status_code in (403, 404)
    assert _get(client, w["owner"], reverse("interest")).status_code in (403, 404)
