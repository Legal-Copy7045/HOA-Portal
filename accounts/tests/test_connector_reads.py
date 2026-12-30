"""The Claude connector's release B reads (D-CONNECTOR): each tool shows what
its page shows this board member and nothing more, never contact details, and
the sysadmin's Claude connections page. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts import connector, connector_reads, connector_tools
from accounts.models import ConnectorGrant
from accounts.tests.test_connector import _fresh, _mcp, _tokens
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

BASE = "https://portal.example.test"


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = BASE


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def on():
    features.set_feature(connector.FEATURE, True, actor=SYSTEM)


def _violation(lot, text="Trash cans left at the curb", state="open"):
    from compliance.models import Violation

    reporter = make_member(board=True)
    return Violation.objects.create(
        lot=lot, category="other", description=text, state=state, reported_by=reporter
    )


def _owner_request(lot, owner, subject="Streetlight out by the entrance"):
    from operations.models import OwnerRequest

    return OwnerRequest.objects.create(
        lot=lot,
        requested_by=owner,
        request_type="maintenance",
        subject=subject,
        description="It has been dark for a week.",
    )


def _meeting(board, title="Board meeting", days=7, kind="board"):
    from governance.models import Meeting

    return Meeting.objects.create(
        title=title,
        kind=kind,
        starts_at=timezone.now() + datetime.timedelta(days=days),
        created_by=board,
    )


def test_every_release_b_tool_names_a_real_page_and_a_board_permission():
    from core.policy import PERMISSIONS

    names = {t.name for t in connector_tools.TOOLS}
    for wanted in (
        "search",
        "arc_queue",
        "arc_request",
        "violations",
        "owner_requests",
        "inspections",
        "meetings",
        "elections",
        "delinquency",
        "payables",
        "financial_statements",
        "budget",
        "reserves",
        "vendors",
        "meeting",
        "votes",
        "home",
        "governing_rules",
    ):
        assert wanted in names, wanted
    for tool in connector_tools.TOOLS:
        reverse(tool.page)
        assert tool.permission in PERMISSIONS
        assert tool.read_only


def test_violations_show_open_ones_with_a_link_and_no_contact_details(board):
    lot = LotFactory()
    _violation(lot, "Call me at 555-867-5309 or mail fence.owner@example.test")
    _violation(lot, "Old one", state="closed")
    out = connector_reads.violations(board, {})
    assert out["total"] == 1
    row = out["items"][0]
    assert row["home"] == f"Lot {lot.number}"
    assert row["link"].startswith(BASE + "/")
    assert "555-867-5309" not in row["description"]
    assert "fence.owner@example.test" not in row["description"]
    assert connector_reads.violations(board, {"open_only": False})["total"] == 2
    with pytest.raises(connector_tools.ToolError):
        connector_reads.violations(board, {"open_only": "yes"})


def test_owner_requests_list_open_ones_soonest_first(board):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    _owner_request(lot, owner)
    out = connector_reads.owner_requests(board, {})
    assert out["total"] == 1
    assert out["items"][0]["subject"] == "Streetlight out by the entrance"
    assert "assigned" in out["items"][0] and "assignee" not in out["items"][0]


def test_meetings_list_coming_ones_and_owners_never_see_executive_sessions(board):
    _meeting(board, "Budget meeting")
    _meeting(board, "Executive session: counsel", kind="executive")
    titles = {m["title"] for m in connector_reads.meetings(board, {})["items"]}
    assert "Budget meeting" in titles
    owner = make_member(lots=[LotFactory()])
    titles = {m["title"] for m in connector_reads.meetings(owner, {})["items"]}
    assert "Executive session: counsel" not in titles
    with pytest.raises(connector_tools.ToolError):
        connector_reads.meetings(board, {"days": 0})


def test_search_leaves_out_people_and_needs_words(board):
    lot = LotFactory()
    _violation(lot, "Purple shed without approval")
    out = connector_reads.search(board, {"query": "purple shed"})
    assert all(r["area"] not in ("People", "Neighbor directory") for r in out["items"])
    with pytest.raises(connector_tools.ToolError):
        connector_reads.search(board, {"query": ""})


def test_arc_request_refuses_what_the_member_may_not_open(board):
    with pytest.raises(connector_tools.ToolError):
        connector_reads.arc_request(board, {"number": "ARC-999999"})
    with pytest.raises(connector_tools.ToolError):
        connector_reads.arc_request(board, {"number": True})


def test_money_tools_answer_in_dollars(board):
    out = connector_reads.delinquency(board, {})
    assert "open_by_age" in out and out["homes"] == len(out["items"])
    pay = connector_reads.payables(board, {})
    assert {g["group"] for g in pay["groups"]}


def test_through_mcp_a_tool_needs_its_page_permission(client, board, on, monkeypatch):
    tokens = _tokens(client, board)[1]
    listed = _mcp(client, tokens["access_token"], "tools/list").json()["result"]["tools"]
    assert {"search", "violations", "delinquency"} <= {t["name"] for t in listed}
    call = _mcp(
        client, tokens["access_token"], "tools/call", {"name": "violations", "arguments": {}}
    )
    assert call.json()["result"]["isError"] is False
    # A board member whose role loses the page's permission is refused, like the page.
    from core import policy

    monkeypatch.setitem(policy.PERMISSIONS, "violation.view_all", frozenset())
    call = _mcp(
        client, tokens["access_token"], "tools/call", {"name": "violations", "arguments": {}}
    )
    assert call.json()["result"]["isError"] is True
    missing = _mcp(
        client, tokens["access_token"], "tools/call", {"name": "search", "arguments": {}}
    )
    assert missing.json()["result"]["isError"] is True


# --- System administration, Claude connections ---------------------------------------------


def test_the_sysadmin_sees_connections_and_ends_one(client, board, on, mailoutbox):
    from community.models import Role

    _tokens(client, board)
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    page = client.get(reverse("connector_admin"))
    assert page.status_code == 200
    assert b"connector-connections" in page.content
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    response = client.post(reverse("connector_admin"), {"grant": grant.pk})
    assert response.status_code == 302
    grant.refresh_from_db()
    assert grant.ended_reason == ConnectorGrant.Ended.REVOKED_BY_OTHER
    assert AuditEvent.objects.filter(action="connector.disconnected", actor=sysadmin).exists()


def test_only_sysadmins_open_the_claude_connections_page(client, board, on):
    client.force_login(board)
    assert client.get(reverse("connector_admin")).status_code == 403
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("connector_admin")).status_code == 403
    assert client.post(reverse("connector_admin"), {"grant": 1}).status_code == 403


def test_the_claude_connections_page_is_404_while_the_connector_is_off(client):
    from community.models import Role

    client.force_login(make_member(roles=[Role.SYSADMIN]))
    assert client.get(reverse("connector_admin")).status_code == 404


def test_the_sysadmin_dashboard_has_a_claude_connections_card(client, on):
    from community.models import Role

    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("sysadmin_home"))
    assert reverse("connector_admin").encode() in page.content


def test_fresh_check_is_not_needed_to_end_a_connection(client, board, on):
    # Ending is protective: never blocked behind a passkey prompt.
    from community.models import Role

    _tokens(client, board)
    sysadmin = make_member(roles=[Role.SYSADMIN])
    _fresh(client, sysadmin)
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    client.post(reverse("connector_admin"), {"grant": grant.pk})
    grant.refresh_from_db()
    assert grant.ended_at is not None


def test_the_dashboard_card_is_gone_while_the_connector_is_off(client):
    # Review SIR-951: a switched-off feature leaves the menu.
    from community.models import Role

    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("sysadmin_home"))
    assert reverse("connector_admin").encode() not in page.content


def test_search_leaves_out_homes_which_match_owner_names():
    # Review SIR-901.
    assert {"people", "directory", "lots"} <= connector_reads.SEARCH_LEFT_OUT


@pytest.mark.parametrize(
    "text",
    [
        "call 555-0142",
        "+44 20 7946 0958",
        "(717) 555-0100",
        "1-717-555-0100",
        "717-555-0100 ext 12",
        "717 - 555 - 0100",
        "717/555/0100",
        "717\u2013555\u20130100",
    ],
)
def test_phone_numbers_are_masked_in_any_common_form(text):
    # Review SIR-902.
    assert "[phone]" in connector_reads._clean(text)


def test_dates_and_amounts_are_not_mistaken_for_phone_numbers():
    text = "Due 2026-12-21, $1,234.56, lot 12, invoice #20261187, ZIP 17055-1234, PO 1234 5678"
    assert connector_reads._clean(text) == text


@pytest.mark.parametrize("number", [" ARC-999998", "ARC 999998", "arc#999998", "999998"])
def test_an_arc_number_is_read_in_any_common_form(board, number):
    # Review SIR-955: each reaches the lookup (and is refused as not found).
    with pytest.raises(connector_tools.ToolError, match="no such request"):
        connector_reads.arc_request(board, {"number": number})


def test_a_connection_that_already_stopped_is_not_ended_by_the_sysadmin(
    client, board, on, mailoutbox, django_capture_on_commit_callbacks
):
    # Review SIR-913 / SIR-952: its real reason stays and nobody is emailed.
    from community.models import Role

    _tokens(client, board)
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    ConnectorGrant.objects.unscoped("t").update(
        last_used_at=timezone.now() - datetime.timedelta(days=connector.IDLE_DAYS, hours=1)
    )
    sysadmin = make_member(roles=[Role.SYSADMIN])
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert connector.end_by_sysadmin(grant.pk, actor=sysadmin) is False
    grant.refresh_from_db()
    assert grant.ended_reason == ConnectorGrant.Ended.EXPIRED
    assert not mailoutbox


@pytest.mark.parametrize(
    "cut",
    [
        "…call Morgan at morgan.reyes@lakevie…",
        "…call Morgan at 717-555-014…",
        "…call Morgan at 717 555 01…",
        "…555 0142 call Morgan…",
    ],
)
def test_a_cut_address_or_number_never_shows_in_a_snippet(cut):
    # Review SIR-502 on 0.182.0: the search cuts its snippets before they are masked.
    out = connector_reads._clean_snippet(cut)
    assert "Morgan" in out or "call" in out
    assert "lakevie" not in out and "555" not in out


def test_a_common_word_shows_every_area(board, monkeypatch):
    from types import SimpleNamespace

    from core import search as portal_search

    def group(label, n):
        return SimpleNamespace(
            area=SimpleNamespace(key=label.lower(), label=label),
            more=False,
            results=[
                SimpleNamespace(title=f"{label} fence {i}", detail="", snippet="", url="/")
                for i in range(n)
            ],
        )

    monkeypatch.setattr(
        portal_search, "search", lambda user, q: [group("Documents", 60), group("Violations", 2)]
    )
    out = connector_reads.search(board, {"query": "fence"})
    assert [r["area"] for r in out["items"]].count("Violations") == 2
    assert out["total"] == 62 and out["shown"] == 50 and out["more_in"] == ["Documents"]


def test_past_due_names_the_former_owners_still_owing(board, monkeypatch):
    from types import SimpleNamespace

    from ledger import former_owners

    row = SimpleNamespace(
        lot=LotFactory(street_address="12 Lakeview Drive"),
        account=SimpleNamespace(number="012-01"),
        balance_cents=12345,
        past_due_cents=12000,
        days_past_due=45,
        status="Statement sent",
        bankrupt=False,
    )
    monkeypatch.setattr(former_owners, "standings", lambda: [row])
    out = connector_reads.delinquency(board, {})
    assert out["former_owners_count"] == 1
    assert out["former_owners_still_owing"][0]["balance"] == "$123.45"
    assert "30 days" in out["lists"] or "every home" in out["lists"]


def test_an_answered_request_comes_after_the_waiting_ones(board):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    answered = _owner_request(lot, owner, "Answered")
    answered.first_response_at = timezone.now()
    answered.respond_by = timezone.localdate() - datetime.timedelta(days=9)
    answered.save()
    _owner_request(lot, owner, "Waiting")
    rows = connector_reads.owner_requests(board, {})["items"]
    assert [r["subject"] for r in rows] == ["Waiting", "Answered"]
    assert rows[1]["respond_by"] is None


def test_the_board_is_told_everything_claude_can_read():
    """The text the second board member approves names each kind of read (SIR-508)."""
    said = next(f for f in features.FEATURES if f.key == connector.FEATURE).description
    for word in ("architectural", "violations", "owner requests", "past due", "vendor bills"):
        assert word in said, word


# --- The pages as they are since 0.183 (review 2026-12-29) ------------------------------------


def test_arc_dates_and_words_are_the_pages_own(board):
    """A request sent back has no running deadline; a denied appeal says so."""
    from arc.models import ArcRequest

    lot = LotFactory()
    owner = make_member(lots=[lot])
    due = timezone.localdate() + datetime.timedelta(days=9)
    made = {
        state: ArcRequest.objects.create(
            lot=lot, applicant=owner.person, title=state, state=state, review_due_on=due
        )
        for state in ("in_review", "changes_requested")
    }
    rows = {r["project"]: r for r in connector_reads.arc_queue(board, {})["items"]}
    assert rows["in_review"]["decision_due"] == due.isoformat()
    assert rows["changes_requested"]["decision_due"] is None
    one = connector_reads.arc_request(board, {"number": made["changes_requested"].pk})
    assert one["decision_due"] is None


@pytest.mark.parametrize(
    ("own", "words"),
    [(True, "Former owner: paused"), (False, "bankruptcy")],
    ids=["own", "others"],
)
def test_a_bankruptcy_is_never_shown_to_its_own_person(board, monkeypatch, own, words):
    from types import SimpleNamespace

    from ledger import former_owners

    row = SimpleNamespace(
        lot=LotFactory(street_address="12 Lakeview Drive"),
        account=SimpleNamespace(number="012-01"),
        balance_cents=12345,
        past_due_cents=12000,
        days_past_due=45,
        bankrupt=True,
        status="Former owner: on hold since the sale (bankruptcy)",
    )
    monkeypatch.setattr(former_owners, "standings", lambda: [row])
    monkeypatch.setattr(former_owners, "is_own", lambda user, account: own)
    (shown,) = connector_reads.delinquency(board, {})["former_owners_still_owing"]
    assert words in shown["status"]
    assert ("bankruptcy" in shown["status"]) is not own


def test_an_election_whose_voting_has_not_opened_says_so(board):
    from governance.models import Election

    now = timezone.now()
    for title, opens in (("Later", now + datetime.timedelta(days=2)), ("Now", now)):
        Election.objects.create(
            title=title,
            seats=1,
            state="voting",
            created_by=board,
            voting_opens_at=opens,
            voting_closes_at=now + datetime.timedelta(days=9),
        )
    rows = {e["title"]: e["status"] for e in connector_reads.elections(board, {})["items"]}
    assert rows == {"Later": "Voting not open yet", "Now": "Voting open"}


def test_ending_a_connection_that_ended_meanwhile_says_so(client, board, on, mailoutbox):
    from community.models import Role

    _tokens(client, board)
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    assert "no question yet" in client.get(reverse("connector_admin")).content.decode()
    connector.disconnect(grant.pk, actor=board)
    page = client.post(reverse("connector_admin"), {"grant": grant.pk}, follow=True)
    assert "had already stopped" in page.content.decode()
    grant.refresh_from_db()
    assert grant.ended_reason == ConnectorGrant.Ended.REVOKED
    assert client.post(reverse("connector_admin"), {"grant": 0}).status_code == 404


# --- The review of the whole release (2026-12-29) ----------------------------------------------


def test_a_number_at_the_cut_is_hidden_before_the_text_is_cut():
    for contact in ("610-555-0142", "casey.morgan@example.test"):
        for back in range(1, len(contact)):
            text = "a " * ((connector_tools.MAX_TEXT - back) // 2) + contact
            shown = connector_reads._clean(text)
            assert contact[:7] not in shown and len(shown) <= connector_tools.MAX_TEXT


def test_the_calendar_hides_contact_details(board):
    _meeting(board, "Call 610-555-0142")
    from governance.models import Meeting

    Meeting.objects.update(location="Ask casey@example.test")
    (row,) = connector_tools.calendar(board, {})["items"]
    assert (row["title"], row["place"]) == ("Call [phone]", "Ask [email]")


def test_a_recused_member_finds_only_the_number_of_an_arc_request(board):
    from arc.models import ArcRequest

    lot = LotFactory()
    recused = make_member(lots=[lot], board=True)
    req = ArcRequest.objects.create(
        lot=lot,
        applicant=recused.person,
        title="Purple shed",
        description="A purple shed behind the garage",
        state="in_review",
    )
    (full,) = connector_reads.search(board, {"query": "purple"})["items"]
    assert "Purple shed" in full["title"]
    (row,) = connector_reads.search(recused, {"query": "purple"})["items"]
    assert row == {
        "area": "Architectural review",
        "title": f"ARC-{req.pk}",
        "you_are_recused": True,
        "link": full["link"],
    }


def test_the_boards_follow_up_date_is_not_told_to_the_member_whose_home_it_is(board):
    lot = LotFactory()
    own = make_member(lots=[lot], board=True)
    v = _violation(lot)
    v.follow_up_on = timezone.localdate() + datetime.timedelta(days=4)
    v.save()
    assert connector_reads.violations(board, {})["items"][0]["follow_up"]
    assert connector_reads.violations(own, {})["items"][0]["follow_up"] is None


def test_the_setup_step_names_everything_claude_can_read():
    from community import setup

    step = next(s for s in setup.STEPS if s.key == "claude_connector")
    for word in ("architectural", "violations", "owner requests", "past due", "vendor bills"):
        assert word in str(step), word


def test_a_very_long_word_is_masked_as_fast_as_any_text():
    """An owner's text has no length limit: the masks read it once (SIR-601)."""
    import time

    began = time.monotonic()
    for text in ("a" * 200_000, "a" * 200_000 + "@", "a@" * 100_000, "7" * 200_000):
        connector_reads._clean(text)
    assert time.monotonic() - began < 5  # over two minutes when each start was tried


def test_every_address_in_a_text_is_hidden():
    text = "Ask morgan.reyes+hoa@lakeview.example.com, or casey@hillcrest.example."
    assert connector_reads._clean(text) == "Ask [email], or [email]."
    assert "@" not in connector_reads._clean("a@b.example+c@d.example")
    assert connector_reads._clean("Meet @ 7 at lot 12") == "Meet @ 7 at lot 12"


def test_inspections_show_each_active_plan_with_its_next_and_last_round(board):
    """The tool failed for everyone in 0.227.0 (a wrong import): nothing had called it."""
    from operations.inspection_models import (
        Inspection,
        InspectionPlan,
        InspectionState,
        Reason,
        Schedule,
    )

    today = timezone.localdate()
    plan = InspectionPlan.objects.create(
        title="Basin walk, call 555-867-5309",
        schedule=Schedule.MONTHS,
        every_months=1,
        starts_on=today,
        created_by=board,
    )
    InspectionPlan.objects.create(
        title="Retired",
        schedule=Schedule.ON_DEMAND,
        active=False,
        starts_on=today,
        created_by=board,
    )
    Inspection.objects.create(plan=plan, state=InspectionState.FILED, filed_at=timezone.now())
    Inspection.objects.create(plan=plan, reason=Reason.STORM, round_due=today)
    out = connector_reads.inspections(board, {})
    (row,) = out["items"]
    assert "555-867-5309" not in row["plan"]
    assert row["next_due"] == today.isoformat()
    assert row["after_storm_due"] == [today.isoformat()]
    assert row["last_filed"] is not None
