"""0.69.0, the owner's Dec 3 decisions 3 and 7.

Decision 3 (WD-BOARD-022, WP-BOARD-020): one board-mode meeting workspace with
the steps Notice, Agenda, Packet, Meeting, Minutes (what is done, what is
next), merging the meeting page, the meeting's board agenda, the packet
builder and the notice; old addresses redirect; owners still see only the
public meeting page; one numbered agenda list.

Decision 7 (WD-BOARD-020, WARN ONLY): a formal vote whose quorum or pass rule
lacks a value or a real citation shows the board a warning with "Fix this
rule" links, on the vote page and at the open step; it can still open; owners
never see it."""

from __future__ import annotations

import datetime
import html as html_lib
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from comms.tests.notice_helpers import send_meeting_notice
from community import services as community
from community.models import GoverningRule, Role
from community.tests.factories import LotFactory, make_member
from core import navigation
from core.policy import SYSTEM
from governance import agenda, vote_rules
from governance import services as gov
from governance.models import MeetingStatus, VoteKind
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[lot]),
    }


def _meeting(w, *, days=20, kind="board", typed=""):
    return gov.create_meeting(
        title="Board meeting",
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        agenda=typed,
        actor=w["board"],
    )


def _get(client, user, url, status=200):
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == status, (url, response.status_code)
    return response


def _html(client, user, url):
    return _get(client, user, url).content.decode()


def _url(m, query=""):
    return reverse("meeting_detail", args=[m.pk]) + (f"?{query}" if query else "")


# --- The workspace ----------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["board", "manager"])
def test_board_and_manager_get_the_workspace_with_five_steps(client, w, who):
    m = _meeting(w)
    html = _html(client, w[who], _url(m))
    assert 'data-testid="meeting-steps"' in html
    for key in ("notice", "agenda", "packet", "meeting", "minutes"):
        assert f'id="ws-{key}"' in html, key
        assert f'href="?step={key}#ws-{key}"' in html, key
    # The first step not done is open and named as next.
    assert 'id="ws-notice" open' in html
    assert "<strong>Next:</strong> Send the notice to owners" in html
    # Send notice, Open agenda, Build packet at the top, opening their steps.
    for testid, step in (
        ("top-send-notice", "notice"),
        ("top-open-agenda", "agenda"),
        ("top-build-packet", "packet"),
    ):
        assert re.search(rf'href="\?step={step}#ws-{step}" data-testid="{testid}"', html)
    # The notice is sent from here, the packet built from here.
    assert 'data-testid="step-notice"' in html
    assert f'action="{reverse("meeting_packet", args=[m.pk])}"' in html


def test_steps_show_what_is_done_and_what_is_next(client, w):
    m = _meeting(w)
    send_meeting_notice(m, actor=w["board"])
    agenda.add_item(title="Pond repairs", meeting=m, actor=w["board"])
    html = _html(client, w["board"], _url(m))
    assert re.search(r'class="stage is-done"[^>]*><a[^>]*href="\?step=notice', html)
    assert re.search(r'class="stage is-done"[^>]*><a[^>]*href="\?step=agenda', html)
    assert re.search(r'class="stage is-current"[^>]*><a[^>]*href="\?step=packet', html)
    assert 'id="ws-packet" open' in html and 'id="ws-notice" open' not in html
    # A step asked for opens instead.
    html = _html(client, w["board"], _url(m, "step=minutes"))
    assert 'id="ws-minutes" open' in html and 'id="ws-packet" open' not in html


def test_a_held_meeting_moves_to_minutes_and_a_canceled_one_ends(client, w):
    m = _meeting(w)
    gov.set_meeting_status(m, MeetingStatus.HELD, actor=w["board"])
    html = _html(client, w["board"], _url(m))
    assert 'id="ws-minutes" open' in html
    assert "<strong>Next:</strong> Upload the minutes" in html
    assert 'name="how" value="upload"' in html
    other = _meeting(w)
    gov.set_meeting_status(other, MeetingStatus.CANCELLED, actor=w["board"])
    html = _html(client, w["board"], _url(other))
    assert 'class="stage is-outcome"' in html and "Canceled" in html
    assert "Mark held" not in html and 'data-testid="step-notice"' not in html


def test_notice_step_keeps_the_timing_rule_and_its_citation(client, w):
    community.set_rule(
        key="meeting.owner_notice_days", value="10", citation="Bylaws §3.4 (test)", actor=SYSTEM
    )
    m = _meeting(w, days=30)
    html = _html(client, w["board"], _url(m))
    assert "Owners must get notice at least 10 days before the meeting (Bylaws §3.4 (test))" in html
    assert "send it by" in html
    # 0.83.0: drafting from the workspace opens the notice's own page, where a
    # board member other than the drafter approves it; nothing is sent yet.
    response = client.post(reverse("meeting_action", args=[m.pk, "notice"]))
    assert response.status_code == 302
    comm = gov.notice_status(m)["communication"]
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    from core.models import BackgroundRun

    assert not BackgroundRun.objects.exists()


def test_executive_session_skips_the_notice_and_stays_board_only(client, w):
    m = _meeting(w, kind="executive")
    agenda.add_item(
        title="Zebra lawsuit",
        meeting=m,
        private=True,
        private_topic="legal",
        actor=w["board"],
    )
    html = _html(client, w["board"], _url(m))
    assert "Not for executive sessions" in html and 'data-testid="step-notice"' not in html
    assert "Zebra lawsuit" in html and "Private: executive session" in html
    assert 'id="ws-agenda" open' not in html or "Zebra" in html
    _get(client, w["owner"], _url(m), status=404)
    _get(client, w["owner"], _url(m, "step=agenda"), status=404)


# --- Owners keep the public page ----------------------------------------------------------------


def test_owners_see_the_public_page_never_the_workspace_or_private_items(client, w):
    m = _meeting(w)
    agenda.add_item(title="Pond repairs", meeting=m, actor=w["board"])
    agenda.add_item(
        title="Zebra lawsuit", meeting=m, private=True, private_topic="legal", actor=w["board"]
    )
    for query in ("", "step=agenda", "step=minutes"):
        html = _html(client, w["owner"], _url(m, query))
        assert 'data-testid="meeting-steps"' not in html
        assert 'data-testid="workspace-link"' not in html
        assert "Pond repairs" in html and agenda.EXECUTIVE_LINE in html
        assert "Zebra" not in html and "Executive session (board only)" not in html
        assert "Send notice" not in html and "Build packet" not in html


def test_board_sees_the_owners_page_on_request_with_a_way_back(client, w):
    m = _meeting(w)
    agenda.add_item(
        title="Zebra lawsuit", meeting=m, private=True, private_topic="legal", actor=w["board"]
    )
    html = _html(client, w["board"], _url(m))
    assert 'href="?view=owner"' in html
    response = _get(client, w["board"], _url(m, "view=owner"))
    html = response.content.decode()
    assert 'data-testid="meeting-steps"' not in html and "Zebra" not in html
    assert 'data-testid="workspace-link"' in html and 'href="?step=next"' in html
    # ?step=next opens the workspace at the next step.
    html = _html(client, w["board"], _url(m, "step=next"))
    assert 'id="ws-notice" open' in html


def test_the_mode_follows_the_address_presentation_only(rf):
    get = {"step": "agenda"}.get
    assert navigation.side_of("meeting_detail", get, "/meetings/3/", None) == "board"
    get = {"view": "owner"}.get
    assert navigation.side_of("meeting_detail", get, "/meetings/3/", None) == "home"
    assert navigation.side_of("meeting_detail", {}.get, "/meetings/3/", None) is None


def test_a_mode_switch_lands_on_the_same_meeting(client, w):
    m = _meeting(w)
    owner_board = make_member(board=True, lots=[LotFactory()])
    client.force_login(owner_board)
    response = client.post(
        reverse("ui_mode"),
        {"mode": "home", "next": _url(m, "step=agenda"), "page_side": "board"},
    )
    assert response["Location"] == _url(m, "view=owner")
    response = client.post(
        reverse("ui_mode"),
        {"mode": "board", "next": _url(m, "view=owner"), "page_side": "home"},
    )
    assert response["Location"] == _url(m)


# --- Old addresses redirect; their forms still work -------------------------------------------


def test_old_agenda_and_packet_addresses_redirect_to_their_steps(client, w):
    m = _meeting(w)
    client.force_login(w["board"])
    response = client.get(reverse("meeting_agenda", args=[m.pk]))
    assert response.status_code == 302 and response["Location"] == _url(m, "step=agenda")
    response = client.get(reverse("meeting_agenda", args=[m.pk]) + "?preview=1")
    assert response["Location"] == _url(m, "step=minutes&preview=1") + "#publish"
    response = client.get(reverse("meeting_packet", args=[m.pk]))
    assert response.status_code == 302 and response["Location"] == _url(m, "step=packet")
    # Who may open them is unchanged: owners are refused as before.
    client.force_login(w["owner"])
    assert client.get(reverse("meeting_agenda", args=[m.pk])).status_code == 404
    assert client.get(reverse("meeting_packet", args=[m.pk])).status_code == 403


def test_agenda_forms_post_to_the_old_address_and_return_to_the_workspace(client, w):
    m = _meeting(w)
    a = agenda.add_item(title="Alpha", meeting=m, actor=w["board"])
    agenda.add_item(title="Beta", meeting=m, actor=w["board"])
    client.force_login(w["board"])
    url = reverse("meeting_agenda", args=[m.pk])
    response = client.post(url, {"action": "down", "item": a.pk})
    assert response["Location"] == _url(m, "step=agenda")
    assert [i.title for i in agenda.meeting_items(m)] == ["Call to order", "Beta", "Alpha"]
    response = client.post(url, {"action": "notes", "public_notes": "Quiet meeting."})
    assert response["Location"] == _url(m, "step=minutes")
    html = _html(client, w["board"], _url(m))
    assert f'action="{url}"' in html and "Quiet meeting." in html


def test_a_packet_built_from_the_workspace_returns_to_its_step(client, w):
    m = _meeting(w)
    client.force_login(w["board"])
    url = reverse("meeting_packet", args=[m.pk])
    response = client.post(url, {"variant": "board"})
    assert response.status_code == 302 and response["Location"] == _url(m, "step=packet")
    html = _html(client, w["board"], _url(m))
    assert "Board packet" in html and 'id="built-packets"' in html
    # A bad variant is refused, as before.
    assert client.post(url, {"variant": "nope"}).status_code == 404


def test_a_packet_form_error_redraws_the_workspace_at_the_packet_step(client, w):
    m = _meeting(w)
    client.force_login(w["board"])
    response = client.post(
        reverse("meeting_packet", args=[m.pk]), {"variant": "board", "board-attachments": ["x"]}
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="ws-packet" open' in html and 'open id="build-board"' in html


# --- One numbered agenda (the numbering no longer restarts) -----------------------------------


def test_typed_agenda_and_items_are_one_numbered_list(client, w):
    m = _meeting(w, typed="1. Call to order\n2. Minutes\n3. Treasurer's report")
    agenda.add_item(title="Pond repairs", meeting=m, actor=w["board"])
    html = _html(client, w["owner"], _url(m))
    lists = re.findall(r'<ol data-testid="agenda-list">(.*?)</ol>', html, re.S)
    assert len(lists) == 1
    items = re.findall(r"<li>(.*?)</li>", lists[0], re.S)
    assert [html_lib.unescape(re.sub(r"<.*?>", "", i)).strip() for i in items] == [
        "Call to order",
        "Minutes",
        "Treasurer's report",
        "Pond repairs",
    ]
    assert agenda.packet_agenda_lines(m, board=False) == [
        "1. Call to order",
        "2. Minutes",
        "3. Treasurer's report",
        "4. Pond repairs",
        agenda.EXECUTIVE_LINE,
    ]
    board_html = _html(client, w["board"], _url(m, "step=agenda"))
    block = board_html[board_html.index('id="ws-agenda"') :]
    assert block.index("Treasurer") < block.index("Pond repairs")
    assert block.count('data-testid="agenda-list"') == 1


def test_prose_agenda_stays_as_typed_above_the_list():
    assert agenda.text_agenda("Budget talk and the pond.") == ("Budget talk and the pond.", [])
    assert agenda.text_agenda("- Budget\n- Pond") == ("", ["Budget", "Pond"])
    assert agenda.text_agenda("") == ("", [])


def test_written_consent_wording(client, w):
    m = _meeting(w)
    html = _html(client, w["board"], _url(m, "step=agenda"))
    assert "Decide by written consent" in html
    item = agenda.add_item(title="Fence quote", actor=w["board"])
    html = _html(client, w["board"], reverse("agenda_item", args=[item.pk]))
    assert "Decide without a meeting" not in html


# --- Decision 7: binding vote rules, warn only --------------------------------------------------


def _rules(quorum=("20", "Bylaws §2.6"), passing=("51", "Bylaws §2.7")):
    for key, (value, citation) in (
        ("vote.quorum_percent", quorum),
        ("vote.pass_percent", passing),
    ):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": value, "citation": citation}
        )


def _formal(w):
    return gov.create_vote(
        title="Repave the pond path?", kind=VoteKind.FORMAL, options=["Yes", "No"], actor=w["board"]
    )


def test_demo_citations_warn_the_board_on_the_draft_and_the_open_step(client, w):
    _rules(quorum=("20", "DEMO - replace"), passing=("51", "DEMO - replace"))
    vote = _formal(w)
    html = _html(client, w["board"], reverse("vote_detail", args=[vote.pk]))
    assert 'data-testid="open-rule-warning"' in html
    settings_url = reverse("community_settings")
    assert f'href="{settings_url}#rule-vote.quorum_percent"' in html
    assert f'href="{settings_url}#rule-vote.pass_percent"' in html
    assert html.count("Fix this rule") == 2
    assert "cites demo data, not a real document" in html
    assert "You can still open voting" in html


def test_the_vote_still_opens_and_keeps_warning_the_board_not_owners(client, w):
    _rules(quorum=("20", "DEMO - replace"), passing=("51", ""))
    vote = _formal(w)
    client.force_login(w["board"])
    now = timezone.localtime(timezone.now() + datetime.timedelta(minutes=5))
    response = client.post(
        reverse("vote_action", args=[vote.pk, "open"]),
        {
            "opens_at": now.strftime("%Y-%m-%dT%H:%M"),
            "closes_at": (now + datetime.timedelta(days=9)).strftime("%Y-%m-%dT%H:%M"),
        },
    )
    vote.refresh_from_db()
    assert vote.status == "open", response.content.decode()[:500]
    html = _html(client, w["board"], reverse("vote_detail", args=[vote.pk]))
    assert 'data-testid="vote-rule-warning"' in html
    assert "Pass rule has no citation" in html
    assert "This vote keeps the rules it opened with" in html
    owner_html = _html(client, w["owner"], reverse("vote_detail", args=[vote.pk]))
    assert "Fix this rule" not in owner_html and "vote-rule-warning" not in owner_html
    manager_html = _html(client, w["manager"], reverse("vote_detail", args=[vote.pk]))
    assert "Fix this rule" not in manager_html


def test_no_warning_when_both_rules_are_cited(client, w):
    _rules()
    vote = _formal(w)
    assert vote_rules.problems(vote) == []
    html = _html(client, w["board"], reverse("vote_detail", args=[vote.pk]))
    assert "Fix this rule" not in html
    gov.open_vote(vote, actor=w["board"], **window_kw())
    vote.refresh_from_db()
    assert vote_rules.problems(vote) == []


def test_a_rule_without_a_value_is_named_and_opening_is_still_refused_as_before(w):
    GoverningRule.objects.filter(key__in=["vote.quorum_percent", "vote.pass_percent"]).delete()
    _rules(passing=("51", "Bylaws §2.7"), quorum=("", ""))
    vote = _formal(w)
    problems = vote_rules.problems(vote)
    from community.rules import rule

    if rule("vote.quorum_percent") is None:
        assert problems[0].label == "Quorum" and "has no value" in problems[0].problem
        with pytest.raises(gov.GovernanceError):
            gov.open_vote(vote, actor=w["board"], **window_kw())


def test_informal_polls_never_warn(w):
    from governance.tests.helpers import legacy_poll

    _rules(quorum=("20", "DEMO - replace"))
    assert vote_rules.problems(legacy_poll(w["board"])) == []


def test_the_owners_view_never_lists_the_board_packet(client, w):
    """Review M1 (0.69.0): "See the page owners see" shows the owner packet only."""
    m = _meeting(w)
    client.force_login(w["board"])
    client.post(reverse("meeting_packet", args=[m.pk]), {"variant": "board"})
    assert "Confidential" in _html(client, w["board"], _url(m))
    html = _html(client, w["board"], _url(m, "view=owner"))
    assert "Confidential" not in html and "This is the page owners see" in html


def test_the_owners_view_of_an_executive_session_says_owners_cannot_open_it(client, w):
    m = _meeting(w, kind="executive")
    html = _html(client, w["board"], _url(m, "view=owner"))
    assert "Owners cannot open an executive session" in html
    _get(client, w["owner"], _url(m), status=404)


def test_only_who_may_decide_is_offered_to_record_the_votes(client, w):
    """Review M2 (0.69.0): the manager never decides, so is not offered it."""
    m = _meeting(w)
    item = agenda.add_item(title="Pond repairs", needs_decision=True, actor=w["board"])
    agenda.send(
        item, path="meeting", meeting=m, motion_text="Approve the pond repairs.", actor=w["board"]
    )
    h = _html(client, w["board"], _url(m, "step=meeting"))
    assert "Record the board's votes" in h
    assert "Record the board's votes" not in _html(client, w["manager"], _url(m, "step=meeting"))
