"""What happened (owner, 2026-12-02): the board-wide activity page. Scoping
per role, owners refused, recusal, executive sessions, payments as daily
totals, filters, pagination, the dashboard link, New since agreeing with the
feed, and the query budget."""

from __future__ import annotations

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from community.models import Lot, Person, Role
from community.tests.factories import LotFactory, make_member
from core import activity
from core import dashboard_zones as zones
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_modes import switch

pytestmark = pytest.mark.django_db

URL = "/board/activity/"


@pytest.fixture
def w():
    from arc.models import ArcRequest
    from ledger import services as ledger
    from operations import services as ops

    lot_a = LotFactory(street_address="11 Activity Lane")
    lot_b = LotFactory(street_address="12 Activity Lane")
    owner = make_member(lots=[lot_a])
    board = make_member(board=True, lots=[lot_b])
    data = {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner": owner,
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "arc": make_member(roles=[Role.ARC_REVIEWER]),
    }
    ops.submit_request(
        lot=lot_a, request_type="general", subject="Gate squeaks", description="?", actor=owner
    )
    with system_access("test"):
        person_a = Person.objects.get(user=owner)
        person_b = Person.objects.get(user=board)
        ArcRequest.objects.create(
            lot=lot_a,
            applicant=person_a,
            title="Garden shed",
            description="x",
            state="in_review",
            submitted_at=timezone.now(),
        )
        # The board member's own home's request: recused (D65).
        data["own_arc"] = ArcRequest.objects.create(
            lot=lot_b,
            applicant=person_b,
            title="Own fence",
            description="x",
            state="in_review",
            submitted_at=timezone.now(),
        )
    for amount in (10000, 5000):
        ledger.record_payment(
            lot=lot_a, amount_cents=amount, received_on=timezone.localdate(), actor=SYSTEM
        )
    return data


def _get(client, user, query=""):
    client.force_login(user)
    if user is not None:
        switch(client, "board")
    return client.get(URL + query)


def _texts(user, **kw):
    return [r.text for r in activity.feed(user, **kw)]


def test_the_board_sees_what_happened_newest_first(client, w):
    r = _get(client, w["board"], "?range=all")
    assert r.status_code == 200
    html = r.content.decode()
    assert "<h1>What happened</h1>" in html
    assert "New owner request: Gate squeaks (11 Activity Lane)" in html
    assert "New ARC request: Garden shed (11 Activity Lane)" in html
    rows = activity.feed(w["board"])
    assert [r.at for r in rows] == sorted((r.at for r in rows), reverse=True)


def test_payments_are_one_total_per_day_never_per_owner(w):
    texts = _texts(w["board"])
    assert "2 payments received, $150.00 in all" in texts
    assert not [t for t in texts if "11 Activity Lane" in t and "payment" in t.lower()]


def test_owners_and_tenants_never_reach_the_page(client, w):
    assert _get_plain(client, w["owner"]).status_code == 404
    assert activity.feed(w["owner"]) == []
    assert not activity.may_open(w["owner"])


def _get_plain(client, user):
    client.force_login(user)
    return client.get(URL)


def test_each_role_sees_only_what_its_role_allows(client, w):
    # The manager: requests and money, no decisions refused; the auditor reads.
    for who in ("manager", "auditor"):
        assert _get_plain(client, w[who]).status_code == 200
    manager = _texts(w["manager"])
    assert any("Gate squeaks" in t for t in manager)
    # An ARC reviewer: the ARC rows only (no money, no owner requests).
    arc = activity.feed(w["arc"])
    assert arc and {r.kind for r in arc} <= {"arc", "documents", "governance"}
    assert not [r for r in arc if r.kind in ("money", "requests", "people")]
    # The auditor has no request queue: no owner request rows.
    assert not [t for t in _texts(w["auditor"]) if "Gate squeaks" in t]


def test_an_arc_reviewers_governance_rows_are_what_every_owner_reads(w):
    """Aikido #30: the ARC reviewer's non-ARC rows are those any owner reads
    anyway (votes, meetings, open resolutions, announcements), no more."""
    from governance.services import create_meeting

    create_meeting(
        title="Spring meeting",
        kind="board",
        starts_at=timezone.now() - datetime.timedelta(hours=1),
        location="Clubhouse",
        actor=w["board"],
    )
    arc_rows = sorted(r.text for r in activity._governance(w["arc"], None, None))
    owner_rows = sorted(r.text for r in activity._governance(w["owner"], None, None))
    assert arc_rows == owner_rows
    assert not [r for r in activity.feed(w["arc"]) if r.kind in ("money", "requests", "people")]


def test_a_recused_matter_says_only_that_something_happened(client, w):
    html = _get(client, w["board"], "?range=all&kind=arc").content.decode()
    assert "Own fence" not in html and "12 Activity Lane" not in html
    assert "Something happened on a matter you are recused from (ARC)" in html
    assert reverse("arc_detail", args=[w["own_arc"].pk]) not in html
    # Another board member is not recused: sees it in full.
    html = _get(client, w["board2"], "?range=all&kind=arc").content.decode()
    assert "New ARC request: Own fence (12 Activity Lane)" in html


def test_search_never_matches_what_a_recused_viewer_cannot_read(client, w):
    """0.64.0 review EXP-001: the search ran on the full text before masking,
    so a recused viewer could test words of a hidden row."""
    html = _get(client, w["board"], "?range=all&q=Own+fence").content.decode()
    assert "Own fence" not in html.split("<main", 1)[-1].split('value="', 1)[0]
    assert "Something happened on a matter you are recused from" not in html
    assert reverse("arc_detail", args=[w["own_arc"].pk]) not in html
    texts = [r.text for r in activity.feed(w["board"], q="own fence")]
    assert texts == []
    # Another board member, not recused, finds it.
    assert any("Own fence" in r.text for r in activity.feed(w["board2"], q="own fence"))


def test_executive_sessions_only_for_those_who_read_board_documents(w):
    from governance.models import Meeting

    with system_access("test"):
        Meeting.objects.create(
            title="Executive session (demo)",
            kind="executive",
            starts_at=timezone.now() + datetime.timedelta(days=3),
            location="Clubhouse",
            created_by=w["board"],
        )
        Meeting.objects.create(
            title="Board meeting (demo)",
            kind="board",
            starts_at=timezone.now() + datetime.timedelta(days=3),
            location="Clubhouse",
            created_by=w["board"],
        )
    # As Meeting.objects.for_user: the board, manager and auditor read board
    # documents and see it; an ARC reviewer, who does not, never does.
    assert any("Executive session (demo)" in t for t in _texts(w["board"]))
    reviewer = _texts(w["arc"])
    assert any("Board meeting (demo)" in t for t in reviewer)
    assert not any("Executive session" in t for t in reviewer)


def test_filters_kind_search_and_range(client, w):
    money = activity.feed(w["board"], kind="money")
    assert money and {r.kind for r in money} == {"money"}
    found = activity.feed(w["board"], q="squeaks")
    assert [r.text for r in found] == ["New owner request: Gate squeaks (11 Activity Lane)"]
    later = timezone.now() + datetime.timedelta(minutes=5)
    assert activity.feed(w["board"], since=later) == []
    html = _get(client, w["board"], "?kind=requests&q=gate").content.decode()
    assert 'aria-current="true">Requests</a>' in html and "Gate squeaks" in html
    assert "Garden shed" not in html
    # Unknown filters are ignored, never an error.
    assert _get(client, w["board"], "?kind=nope&range=nope&page=x").status_code == 200


def test_pagination_fifty_a_page(client, w, monkeypatch):
    rows = [
        activity.Row(timezone.now() - datetime.timedelta(minutes=n), "money", f"Row {n}")
        for n in range(120)
    ]
    monkeypatch.setattr(activity, "feed", lambda user, **kw: list(rows))
    html = _get(client, w["board"]).content.decode()
    assert html.count('data-testid="activity-row"') == activity.PAGE_SIZE == 50
    assert "Page 1 of 3" in html
    html = client.get(URL + "?page=3").content.decode()
    assert html.count('data-testid="activity-row"') == 20


def test_default_range_is_since_the_last_sign_in(client, w, monkeypatch):
    back = timezone.now() - datetime.timedelta(days=2)
    monkeypatch.setattr(zones, "previous_sign_in", lambda user: back)
    html = _get(client, w["board"]).content.decode()
    day = timezone.localtime(back).date()
    assert f'aria-current="true">Since {day:%B} {day.day}</a>' in html


def test_new_since_counts_agree_with_the_feed(w):
    since = timezone.now() - datetime.timedelta(hours=1)
    lines = {line["text"] for line in zones.since_lines(w["board"], since)}
    feed = _texts(w["board"], since=since)
    assert "1 new owner request" in lines and "2 new ARC submissions" in lines
    assert sum(t.startswith("New owner request:") for t in feed) == 1
    assert sum(t.startswith("New ARC request:") for t in feed) == 2
    assert "2 payments received, $150.00 in all" in lines
    assert "2 payments received, $150.00 in all" in feed


def test_the_dashboard_links_see_everything_that_happened(client, w):
    html = _get(client, w["board"]).content.decode()
    if 'data-testid="since-last-visit"' in html:
        part = html.split('data-testid="since-last-visit"', 1)[1].split("</section>", 1)[0]
        assert f'href="{URL}"' in part and "See everything that happened" in part
    client.force_login(w["owner"])
    assert "See everything that happened" not in client.get("/").content.decode()


def test_the_association_overview_has_the_tile_not_the_menu(client, w):
    client.force_login(w["board"])
    switch(client, "board")
    hub = client.get(reverse("association_hub")).content.decode()
    assert f'href="{URL}"' in hub and "What happened" in hub
    nav = client.get(reverse("home")).context["nav"]
    labels = [i["label"] for s in nav["sections"] for i in s["items"]]
    assert "What happened" not in labels


@pytest.mark.usefixtures("fixed_day")  # January adds the 1099s: 28 reads, always the same
def test_the_page_stays_within_its_query_budget(client, w):
    from core.tests.test_query_budget import _fixed_start

    client.force_login(w["board"])
    switch(client, "board")
    _fixed_start()  # no per-process copy runs out between the two visits (0.89.0)
    client.get(URL + "?range=all")
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(URL + "?range=all").status_code == 200
    assert len(ctx.captured_queries) <= BUDGET, len(ctx.captured_queries)


def test_the_recusal_pass_reads_only_the_page_shown(client, w, monkeypatch):
    """The feed's sources read a fixed number of queries; only the 50 rows
    shown are checked for recusal, never every row."""
    from core import conflicts

    with system_access("test"):
        lot = Lot.objects.get(pk=w["lot_a"].pk)
    rows = [activity.Row(timezone.now(), "requests", f"Row {n}", subject=lot) for n in range(120)]
    monkeypatch.setattr(activity, "feed", lambda user, **kw: list(rows))
    calls = []
    monkeypatch.setattr(conflicts, "own_matter", lambda user, obj, **kw: calls.append(1) or False)
    _get(client, w["board"])
    # The page's 50 rows (the menu and My items ask a few times of their own).
    assert activity.PAGE_SIZE <= len(calls) < activity.PAGE_SIZE + 10 < len(rows)


# Measured on this fixture (the menu, My items and one query per feed source,
# plus the recusal pass over the rows shown); see core/tests/test_query_budget.py.
# 0.88.0: +1 resale certificate requests in My items (D187), +4 paper statements
# always on (see test_query_budget.py).
# Measured once every 0.88.0 branch met; 0.90.0 +2 (live meeting My items); 2026-12-12 +4
# (write-offs, opening corrections, estimates and contracts waiting for a board member).
# 0.116.0 +1: My items reads whether a closed year's Annual Board Letter is skipped (D-LETTER-SKIP).
# PR 417 +1: the board backup check counts passkeys and apps (one query).
# D-NOTICE-AUTO +1: My items reads once whether the board ever let the portal send its
# standard notices.
# D-REFUND-REQUEST +1: My items reads open refund requests (one query).
# 0.220.0 +1: My items reads the letters the board mails itself (one query).
# 0.229.0 +1: an approved transfer to the reserve still waiting for the bank.
BUDGET = 248


def test_new_since_counts_only_arc_submissions_needing_action(w):
    # Owner 2026-12-04: a decided or withdrawn ARC request is not new work.
    from arc.models import ArcRequest

    since = timezone.now() - datetime.timedelta(hours=1)
    with system_access("test"):
        ArcRequest.objects.filter(title="Garden shed").update(state="approved")
    lines = {line["text"] for line in zones.since_lines(w["board"], since)}
    assert "1 new ARC submission" in lines
    with system_access("test"):
        ArcRequest.objects.filter(title="Own fence").update(state="withdrawn")
    lines = {line["text"] for line in zones.since_lines(w["board"], since)}
    assert not any("ARC submission" in t for t in lines)
