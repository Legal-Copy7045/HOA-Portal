"""Walkthrough 0.68.0, wording (b068): saying what each person can do.

Fictional data only. Each test signs in as one role and reads the page that
role sees; nothing here changes who may do what (the access checks at the
end of each group prove the board's new buttons stay the board's)."""

import datetime
import re
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Account, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db


def contact_of(kind: str, lot=None):
    """A login that is a ``kind`` contact (tenant, view_only, authorized) of a
    home owned by someone else."""
    lot = lot or LotFactory()
    make_member(lots=[lot])
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    user = make_member()
    community.add_account_contact(account, person=user.person, kind=kind, actor=SYSTEM)
    return user


def _page(client, user, url):
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200, url
    return response.content.decode()


def _h1(html: str) -> str:
    return re.sub(r"<[^>]+>", "", re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S).group(1)).strip()


# --- 1. A tenant's own words (WD-HOME-013, WP-HOME-022, WP-HOME-012) ---------------------


def _open_survey(board):
    from governance import surveys

    today = timezone.localdate()
    survey = surveys.create_survey(
        title="Pool hours",
        audience="residents",
        opens_on=today,
        closes_on=today + datetime.timedelta(days=7),
        actor=board,
    )
    surveys.add_question(survey, kind="text", prompt="Your ideas?", actor=board)
    surveys.open_survey(survey, actor=board)
    return survey


def test_a_tenant_answers_a_survey_never_votes(client):
    board = make_member(board=True, lots=[LotFactory()])
    _open_survey(board)
    tenant = contact_of("tenant")
    home = _page(client, tenant, reverse("home"))
    assert "Answer survey" in home
    assert "Vote now" not in home and ">Vote<" not in home


def test_a_tenant_with_two_surveys_gets_one_answer_row():
    from core import dashboard_zones as zones
    from core.my_items import BALLOT, Item

    rows = [
        Item("Voting", f"Survey: {n}", "", "/s/", kind=BALLOT, action_label="Answer survey")
        for n in ("A", "B")
    ]
    group = zones.ballot_group(rows)
    assert group.title == "Surveys: 2 waiting for you" and group.action_label == "Answer surveys"
    rows.append(Item("Voting", "Vote: C", "", "/v/", kind=BALLOT))
    mixed = zones.ballot_group(rows)
    assert mixed.title.startswith("Votes and surveys") and mixed.action_label == "Vote"


def test_getting_started_says_nothing_about_billing_to_a_tenant(client):
    from community import checklist

    tenant = contact_of("tenant")
    ask = {s.key: s for s in checklist.steps(tenant)}["ask"]
    assert "billing" not in ask.detail


def test_a_tenants_dashboard_says_whose_home_it_is(client):
    lot = LotFactory()
    tenant = contact_of("tenant", lot)
    home = _page(client, tenant, reverse("home"))
    subtitle = re.search(r'data-testid="hub-subtitle">([^<]*)<', home).group(1)
    assert subtitle == f"Tenant at {lot.label}"


# --- 2. My profile shows only what applies (WD-HOME-023) ---------------------------------


def test_profile_for_a_tenant_has_no_directory_statement_notices_or_finance_words(client):
    page = _page(client, contact_of("tenant"), reverse("my_profile"))
    # 0.108.0: no owner directory choice (hide_details) for a tenant; a resident
    # may opt in to their home's card instead, off until they choose it.
    assert 'name="in_directory"' not in page and 'name="hide_details"' not in page
    assert 'data-testid="resident-directory-card"' in page
    box = re.search(r'<input[^>]*name="resident_in_directory"[^>]*>', page)
    assert box and "checked" not in box.group(0)
    assert 'data-testid="statement-follows-choice"' not in page
    assert 'id="notices"' not in page
    assert 'data-testid="explain-words-card"' not in page
    # 0.88.0: the Email updates card; no Owner directory card for a tenant.
    assert "<h2>Email updates</h2>" in page and 'name="weekly_digest"' in page
    assert 'data-testid="directory-card"' not in page


def test_profile_for_a_view_only_contact_has_no_directory_but_keeps_the_rest(client):
    page = _page(client, contact_of("view_only"), reverse("my_profile"))
    assert 'name="hide_details"' not in page
    # They read the account and the budget, so statements and finance words
    # stay; the statement follows their one delivery choice (0.86.0).
    assert 'data-testid="statement-follows-choice"' in page and 'name="choice"' in page
    assert 'data-testid="explain-words-card"' in page
    assert "Official notices go to the owners on the deed." in page


def test_profile_for_an_owner_keeps_the_directory(client):
    page = _page(client, make_member(lots=[LotFactory()]), reverse("my_profile"))
    assert 'name="hide_details"' in page and "<h2>Neighbor directory</h2>" in page
    assert 'data-testid="explain-words-card"' in page


def test_a_tenant_saving_choices_keeps_their_statement_setting(client):
    from community.models import ContactProfile

    tenant = contact_of("tenant")
    client.force_login(tenant)
    response = client.post(reverse("my_profile"), {"section": "prefs", "weekly_digest": "weekly"})
    assert response.status_code == 302
    with system_access("t"):
        profile = ContactProfile.objects.get(person__user=tenant)
    assert profile.weekly_digest is True and profile.consent_changed_at is None


# --- 3. One portal name (WP-HOME-027) ----------------------------------------------------


@pytest.mark.parametrize("kind", ["tenant", "view_only", "authorized", None])
def test_the_menu_names_the_community_portal_and_the_role(client, kind):
    user = contact_of(kind) if kind else make_member(lots=[LotFactory()])
    page = _page(client, user, reverse("help"))
    assert "Owner portal" not in page
    brand = re.search(r'data-testid="brand-text">(.*?)</span></a>', page, re.S).group(1)
    assert " portal</span>" not in brand  # 0.88.0: "Portal" is redundant in the menu title
    assert '<span class="brand-name"' in brand
    role = re.search(r'data-testid="brand-role">([^<]*)<', brand).group(1)
    assert (
        role
        == {
            "tenant": "Tenant",
            "view_only": "View-only contact",
            "authorized": "Account contact",
            None: "Owner",
        }[kind]
    )


# --- 4. Vote rules in a sentence (WD-HOME-008, WP-HOME-010) -------------------------------


def test_rules_sentence_follows_the_counting():
    from governance.models import Vote

    vote = Vote(quorum_percent=20, pass_percent=51, eligible_lots=44)
    assert vote.rules_sentence == (
        "At least 20% of homes must vote (9 of 44); it passes when one choice gets at "
        "least 51% of the ballots cast and more than any other."
    )
    assert "at least half" in Vote(quorum_percent=10, pass_percent=50).rules_sentence
    assert Vote().rules_sentence == ""
    demo = Vote(rules_citation="Quorum: DEMO - replace; pass: Bylaws §4")
    assert demo.rules_source == "Quorum: demo data, not a real document; pass: Bylaws §4"


@pytest.fixture
def voting():
    from governance import elections
    from governance import services as gov
    from governance.models import VoteKind

    board = make_member(board=True, lots=[LotFactory()])
    owner = make_member(lots=[LotFactory()])
    community.set_rule(key="vote.quorum_percent", value="20", citation="Bylaws §3", actor=board)
    community.set_rule(key="vote.pass_percent", value="51", citation="Bylaws §4", actor=board)
    vote = gov.create_vote(
        title="Speed humps", kind=VoteKind.FORMAL, options=["Yes", "No"], actor=board
    )
    gov.open_vote(vote, actor=board, **window_kw())
    election = elections.create_election(title="Board seat", seats=1, actor=board)
    elections.nominate(election, person=owner.person, actor=owner)
    elections.open_voting(election, actor=board, **window_kw())
    return {"board": board, "owner": owner, "vote": vote, "election": election}


def test_vote_page_states_the_rules_in_a_sentence(client, voting):
    page = _page(client, voting["owner"], reverse("vote_detail", args=[voting["vote"].pk]))
    rules = page[page.index('data-testid="vote-rules"') :][:600]
    assert "Rules applied" not in page
    assert "% of homes must vote" in rules and "of the ballots cast" in rules
    assert "Bylaws §3" in rules


def test_one_seat_ballot_says_choose_one_person(client, voting):
    page = _page(client, voting["owner"], reverse("election_detail", args=[voting["election"].pk]))
    assert "Choose one person" in page and "Choose up to 1" not in page


# --- 5. Plain finance words first (WD-BOARD-005, WP-BOARD-019) ----------------------------


def test_every_finance_card_says_when_it_is_needed():
    from ledger import finance_overview as fo

    missing = [c.url_name + c.anchor for c in fo.CARDS if c.url_name + c.anchor not in fo.WHEN]
    assert not missing


def test_finance_overview_puts_plain_words_first(client):
    board = make_member(board=True)
    page = _page(client, board, reverse("finance_overview"))
    assert re.search(r"What owners owe us <span[^>]*>\(receivables\)</span>", page)
    assert page.count('data-testid="finance-when"') == page.count('data-testid="finance-card"')


# --- 6. Short work-item titles (WP-BOARD-007) ---------------------------------------------


def test_thin_coverage_is_not_a_work_item():
    # WP-BOARD-007 was a shorter title; WD-BOARD-009 (same release) moved the
    # condition to the board dashboard's Association health card instead.
    from core.my_items import items_for

    board = make_member(board=True)
    with mock.patch("core.policy.thinly_covered_actions", return_value={"a": 1, "b": 1}):
        titles = [i.title for i in items_for(board)]
    assert not any("second person" in t or "two-step sign-in" in t for t in titles)


# --- 7, 8. One name for home changes; owner questions (WD-HOME-004, WD-BOARD-014) ---------


def test_owner_home_change_requests_heading(client):
    owner = make_member(lots=[LotFactory()])
    page = _page(client, owner, reverse("arc_list") + "?mine=1")
    assert _h1(page) == "Home change requests (ARC)"
    assert "Start a home change request" in page


def test_board_requests_page_is_the_one_inbox(client):
    # D179 (owner 2026-12-08): "Owner questions and problems" became the Inbox.
    board = make_member(board=True)
    page = _page(client, board, reverse("inbox"))
    assert _h1(page) == "Inbox"
    client.force_login(board)
    assert client.get(reverse("requests"))["Location"] == reverse("inbox") + "?view=owners"
    owner = make_member(lots=[LotFactory()])
    assert _h1(_page(client, owner, reverse("requests") + "?mine=1")) == "My requests"


# --- 9. Resolutions and the calendar (WD-HOME-025, WD-BOARD-034) --------------------------


def test_resolutions_say_passed_and_link_the_one_replaced(client):
    from governance import services as gov

    board = make_member(board=True)
    first = gov.record_resolution(
        kind="policy",
        title="Trash cans",
        text="Out of sight.",
        adopted_on=datetime.date(2026, 3, 1),
        votes_for=5,
        actor=board,
    )
    gov.record_resolution(
        kind="policy",
        title="Trash cans, revised",
        text="Out of sight by 8pm.",
        adopted_on=datetime.date(2026, 6, 1),
        votes_for=4,
        votes_against=1,
        supersedes=first,
        actor=board,
    )
    page = _page(client, make_member(lots=[LotFactory()]), reverse("resolutions"))
    assert "Passed: 4 for, 1 against, 0 abstained" in page
    assert f'href="?all=1#res-{first.pk}"' in page and "Vote 4-1-0" not in page


@pytest.fixture
def event():
    from comms import rsvp
    from comms import services as comms

    board = make_member(board=True)
    e = comms.create_event(
        title="Spring picnic", starts_at=timezone.now() + datetime.timedelta(days=3), actor=board
    )
    rsvp.save_settings(e, enabled=True, actor=board)
    e.refresh_from_db()
    return {"board": board, "event": e}


def test_calendar_separates_my_rsvp_from_cancelling_the_event(client, event):
    from comms import rsvp

    owner = make_member(lots=[LotFactory()])
    rsvp.answer(event["event"], answer="going", actor=owner)
    page = _page(client, owner, reverse("calendar"))
    assert 'data-testid="cancel-my-rsvp"' in page and 'data-testid="cancel-event"' not in page
    board_page = _page(client, event["board"], reverse("calendar"))
    # Owner 2026-12-07: not on the calendar's card; on the event's own page.
    assert "Cancel this event</button>" not in board_page
    assert ">Cancel</button>" not in board_page
    event_page = _page(client, event["board"], reverse("event_detail", args=[event["event"].pk]))
    assert "Cancel this event</button>" in event_page


def test_cancel_my_rsvp_records_not_going(client, event):
    from comms.models import EventRsvp

    owner = make_member(lots=[LotFactory()])
    from comms import rsvp

    rsvp.answer(event["event"], answer="going", actor=owner)
    page = _page(client, owner, reverse("event_detail", args=[event["event"].pk]))
    assert 'data-testid="cancel-my-rsvp"' in page
    client.post(reverse("event_rsvp", args=[event["event"].pk]), {"answer": "not_going"})
    with system_access("t"):
        assert EventRsvp.objects.get(event=event["event"], person=owner.person).answer == (
            "not_going"
        )
    page = _page(client, owner, reverse("event_detail", args=[event["event"].pk]))
    assert 'data-testid="cancel-my-rsvp"' not in page


# --- 10. Duties and controls agree with Board permissions (WD-BOARD-037) -------------------


def test_duties_page_says_what_board_permissions_says(client):
    board = make_member(board=True)
    page = _page(client, board, reverse("finance_duties"))
    rule = page[page.index('data-testid="offices-rule"') :][:900]
    assert "unless the board narrows one to certain offices" in rule
    assert f'href="{reverse("board_permissions")}"' in rule
    assert "Offices grant nothing extra in the portal" not in page
    auditor = make_member(roles=[Role.AUDITOR])
    page = _page(client, auditor, reverse("finance_duties"))
    rule = page[page.index('data-testid="offices-rule"') :][:900]
    # The auditor cannot open Board permissions, so it is named, not linked.
    assert f'href="{reverse("board_permissions")}"' not in rule


# --- 11. Inviting one person (WP-BOARD-013) ----------------------------------------------


def test_send_invitation_is_at_the_top_of_a_person_without_a_login(client):
    board = make_member(board=True)
    person = community.record_person(
        display_name="Fictional Newcomer", email="newcomer@example.com", actor=SYSTEM
    )
    page = _page(client, board, reverse("person_detail", args=[person.pk]))
    head = page[page.index('class="page-head"') : page.index('id="person-homes"')]
    assert 'data-testid="invite-top"' in head and 'data-testid="login-status"' in head
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("person_detail", args=[person.pk])).status_code in (403, 404)
    # The button posts to the existing invitation, which stays the board's.
    assert client.post(reverse("invite_person", args=[person.pk])).status_code in (403, 404)


def test_no_invite_button_for_someone_with_a_login(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    page = _page(client, board, reverse("person_detail", args=[owner.person.pk]))
    assert 'data-testid="invite-top"' not in page


# --- 12. Meeting page tools and the packet builder (WP-BOARD-020, WD-BOARD-023) -----------


@pytest.fixture
def meeting():
    from documents import services as documents
    from documents.tests.helpers import pdf as pdf_upload
    from governance import agenda
    from governance import services as gov

    board = make_member(board=True, lots=[LotFactory()])
    m = gov.create_meeting(
        title="December board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=10),
        actor=board,
    )
    quote = documents.create_document(
        title="Pond repair quote",
        category="financial",
        visibility="owners",
        file=pdf_upload("quote.pdf"),
        actor=board,
    )
    other = documents.create_document(
        title="Old audit papers",
        category="financial",
        visibility="owners",
        file=pdf_upload("audit.pdf"),
        actor=board,
    )
    memo = documents.create_document(
        title="Counsel memo",
        category="other",
        visibility="board",
        file=pdf_upload("memo.pdf"),
        actor=board,
    )
    agenda.add_item(title="Pond repairs", meeting=m, document_ids=[quote.pk], actor=board)
    agenda.add_item(
        title="Legal advice",
        meeting=m,
        private=True,
        private_topic="legal",
        document_ids=[memo.pk],
        actor=board,
    )
    return {"board": board, "m": m, "quote": quote, "other": other, "memo": memo}


def test_meeting_page_has_the_three_tools_at_the_top_for_the_board_only(client, meeting):
    url = reverse("meeting_detail", args=[meeting["m"].pk])
    page = _page(client, meeting["board"], url)
    head = page[page.index('class="page-head"') : page.index('data-testid="meeting-steps"')]
    for testid in ("top-send-notice", "top-open-agenda", "top-build-packet"):
        assert f'data-testid="{testid}"' in head
    assert 'id="step-notice"' in page
    owner_page = _page(client, make_member(lots=[LotFactory()]), url)
    for testid in ("top-send-notice", "top-open-agenda", "top-build-packet"):
        assert f'data-testid="{testid}"' not in owner_page


def test_packet_builder_ticks_the_agendas_documents(client, meeting):
    from governance.packet_views import PacketForm

    board, m = meeting["board"], meeting["m"]
    board_form = PacketForm(user=board, meeting=m, variant="board")
    assert set(board_form.fields["attachments"].initial) == {
        meeting["quote"].pk,
        meeting["memo"].pk,
    }
    owner_form = PacketForm(user=board, meeting=m, variant="owner")
    # Only the public item's owner-visible document: never the private item's memo.
    assert owner_form.fields["attachments"].initial == [meeting["quote"].pk]
    page = _page(client, board, reverse("meeting_detail", args=[m.pk]) + "?step=packet")
    assert 'data-check-filter="attach-list-board"' in page
    assert 'data-testid="agenda-preselected"' in page
    assert re.search(rf'value="{meeting["quote"].pk}"[^>]*checked', page)
    assert not re.search(rf'value="{meeting["other"].pk}"[^>]*checked', page)
