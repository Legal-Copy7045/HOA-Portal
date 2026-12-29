"""Our community (0.81.0, owner request 2026-12-06): the home's "Our
community" button and its page. Each card only where the viewer's role may
open the linked page and its feature is on; Neighbors is a count, never
names; the task grid stays even."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, make_member
from core import dashboard_zones as zones
from core import features, navigation, policy
from core.scoping import system_access
from core.tests.test_nav_streamline import _contact, menu

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


def _all_on(monkeypatch, off=()):
    monkeypatch.setattr(features, "enabled", lambda key, request=None: key not in off)
    real = features.url_name_enabled

    def url_on(name, request=None):
        key = features.BY_URL.get(name or "")
        if key in off:
            return False
        if name in features.ANY_OF:
            return any(k not in off for k in features.ANY_OF[name])
        return True if key else real(name, request)

    monkeypatch.setattr(features, "url_name_enabled", url_on)


def _tenant():
    lot = LotFactory()
    make_member(lots=[lot])  # the account the tenant is on
    return _contact(lot, "tenant")


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _share_in_directory(user):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=_person(user), defaults={"in_directory": True}
        )


def _committee(board, name="Fictional Garden Club", member=None):
    from governance import services as governance

    committee = governance.create_committee(
        name=name, purpose="Keeps the entrance beds planted.", actor=board
    )
    if member is not None:
        governance.appoint_committee_member(committee, person=_person(member), actor=board)
    return committee


def _page(client, user):
    client.force_login(user)
    response = client.get(reverse("our_community"))
    assert response.status_code == 200
    return response.content.decode()


# --- The button and the grid ---------------------------------------------------------


def test_the_button_follows_phone_and_email(owner):
    tasks = zones.owner_tasks(owner)
    keys = [t["key"] for t in tasks]
    assert keys.index("community") == keys.index("contact") + 1
    t = tasks[keys.index("community")]
    assert t["title"] == "Our community"
    assert t["sub"] == "Neighbors, committees and what's going on"
    assert t["sub_short"] == "What's going on"
    assert t["url"] == reverse("our_community")
    assert t["icon"] == "heart"


def test_owner_home_grid_reads_arc_decisions_contact_community_then_help(client, owner):
    """With the balance card shown, the balance button is dropped: the grid is
    ARC | Board decisions, Find a document | Phone and email, then Our community and Get
    help wide."""
    client.force_login(owner)
    home = client.get(reverse("home")).context["dash"]["home"]
    if not home["balances"]:
        pytest.skip("no balance card in this fixture")
    keys = [(t["key"], bool(t.get("wide"))) for t in home["tasks"]]
    assert keys == [
        ("arc", False),
        ("decisions", False),
        ("documents", False),
        ("contact", False),
        ("community", True),
        ("help", True),
    ]


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5])
def test_even_grid_spans_the_last_narrow_button_only_when_odd(n):
    tasks = [{"key": str(i)} for i in range(n)] + [{"key": "help", "wide": True}]
    zones.even_grid(tasks)
    narrow = [t for t in tasks if not t.get("wide")]
    assert len(narrow) % 2 == 0
    assert tasks[-1]["wide"]
    assert bool(tasks[n - 1].get("wide")) == (n % 2 == 1)


def test_a_tenants_home_grid_is_even(client, owner):
    tenant = _tenant()
    client.force_login(tenant)
    tasks = client.get(reverse("home")).context["dash"]["home"]["tasks"]
    keys = [t["key"] for t in tasks]
    assert "community" in keys and "arc" not in keys and "balance" not in keys
    assert len([t for t in tasks if not t.get("wide")]) % 2 == 0
    html = client.get(reverse("home")).content.decode()
    assert 'data-testid="owner-task-community"' in html


def test_no_button_without_the_permission():
    """A former owner (no community pages) gets no Our community button."""
    from core.tests.test_nav_streamline import _former_owner

    former = _former_owner()
    assert not policy.can(former, "community.overview")
    assert "community" not in {t["key"] for t in zones.owner_tasks(former)}


# --- Navigation ----------------------------------------------------------------------


def test_our_community_leads_the_owners_community_group(client, owner):
    assert menu(client, owner)["Community"][0] == "Our community"
    assert "our_community" in dict(navigation.OWNER_GROUPS)["Community"]


def test_a_tenant_has_it_in_the_menu(client):
    tenant = _tenant()
    assert "Our community" in menu(client, tenant)["Community"]


# --- Who may open the page -----------------------------------------------------------


def test_anonymous_is_sent_to_sign_in(client):
    response = client.get(reverse("our_community"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_every_community_role_may_open_it_and_a_former_owner_may_not(client, board):
    from core.tests.test_nav_streamline import role_users

    users = role_users(board)
    for who in ("owner", "authorized", "view_only", "tenant", "board", "manager", "auditor"):
        client.force_login(users[who])
        assert client.get(reverse("our_community")).status_code == 200, who
    client.force_login(users["former_owner"])
    assert client.get(reverse("our_community")).status_code in (403, 404)


# --- Cards by role and feature -------------------------------------------------------


def test_owner_sees_every_card_with_the_features_on(client, owner, monkeypatch):
    _all_on(monkeypatch)
    html = _page(client, owner)
    for card in ("coming", "say", "committees", "neighbors", "places", "projects", "news"):
        assert f'data-testid="oc-{card}"' in html, card


def test_a_switched_off_feature_hides_its_card(client, owner, monkeypatch):
    _all_on(
        monkeypatch,
        off={"committees", "directory", "reservations", "capital_projects", "announcements"},
    )
    html = _page(client, owner)
    for card in ("neighbors", "places", "projects", "news"):
        assert f'data-testid="oc-{card}"' not in html, card
    assert 'data-testid="oc-coming"' in html
    # 0.89.0: Board and committees still lists the Board with committees off.
    assert 'data-testid="oc-committees"' in html


def test_votes_and_surveys_off_hides_have_your_say(client, owner, monkeypatch):
    _all_on(monkeypatch, off={"votes", "elections", "surveys"})
    assert 'data-testid="oc-say"' not in _page(client, owner)


def test_a_tenant_sees_no_neighbors_and_cannot_book_for_nothing(client, monkeypatch):
    """Tenants may not open the owner directory (directory.view), so no
    Neighbors card; the other cards follow their own permissions."""
    _all_on(monkeypatch)
    tenant = _tenant()
    html = _page(client, tenant)
    assert 'data-testid="oc-neighbors"' not in html
    assert not policy.can(tenant, "directory.view")
    assert 'data-testid="oc-committees"' in html


def test_neighbors_is_a_count_and_never_names(client, owner, monkeypatch):
    _all_on(monkeypatch)
    sharing = make_member(lots=[LotFactory()])
    _share_in_directory(sharing)
    _share_in_directory(owner)
    html = _page(client, owner)
    assert "2 neighbors share their contact details" in html
    main = html.split("<main", 1)[-1]
    for user in (sharing, owner):
        person = _person(user)
        card = main.split('data-testid="oc-neighbors"', 1)[1].split("</section>", 1)[0]
        assert person.display_name not in card
    assert reverse("directory") in html


def test_directory_names_never_appear_on_the_page(client, owner, monkeypatch):
    """Someone listed in the directory (and on no committee) is never named here."""
    _all_on(monkeypatch)
    sharing = make_member(lots=[LotFactory()])
    _share_in_directory(sharing)
    html = _page(client, owner).split("<main", 1)[-1]
    assert _person(sharing).display_name not in html


def test_committees_show_purpose_and_the_open_link_for_members(client, board, owner, monkeypatch):
    _all_on(monkeypatch)
    member = make_member(lots=[LotFactory()])
    committee = _committee(board, member=member)
    html = _page(client, owner)
    assert "Fictional Garden Club" in html
    assert "Keeps the entrance beds planted." in html
    # 0.89.0 (owner 2026-12-09): no members on the card.
    assert _person(member).display_name not in html
    # Owner A is not on it: no link into its space.
    assert reverse("committee_detail", args=[committee.pk]) not in html
    assert reverse("committee_detail", args=[committee.pk]) in _page(client, member)


def test_a_social_committee_has_no_message_button_here(client, board, owner, monkeypatch):
    """0.89.0 (owner 2026-12-09): Message the committee left the card (it stays
    on the committee's events)."""
    from governance.models import Committee, CommitteeKind

    _all_on(monkeypatch)
    committee = _committee(board, name="Fictional Social Club")
    Committee.objects.filter(pk=committee.pk).update(kind=CommitteeKind.SOCIAL)
    html = _page(client, owner)
    assert reverse("committee_conversation_start", args=[committee.pk]) not in html
    assert 'data-testid="oc-message-committee"' not in html


def test_coming_up_lists_events_with_rsvp_and_board_only_events_stay_hidden(
    client, board, owner, monkeypatch
):
    from comms.models import Audience, Event

    _all_on(monkeypatch)
    soon = timezone.now() + datetime.timedelta(days=3)
    with system_access("test"):
        picnic = Event.objects.create(
            title="Fictional Fall Picnic", starts_at=soon, rsvp_enabled=True, created_by=board
        )
        Event.objects.create(
            title="Fictional board retreat",
            starts_at=soon,
            audience=Audience.BOARD,
            created_by=board,
        )
        Event.objects.create(
            title="Fictional far-off event",
            starts_at=timezone.now() + datetime.timedelta(days=60),
            created_by=board,
        )
    html = _page(client, owner)
    assert "Fictional Fall Picnic" in html
    assert reverse("event_detail", args=[picnic.pk]) + "#rsvp" in html
    assert "Fictional board retreat" not in html
    assert "Fictional far-off event" not in html


def test_have_your_say_lists_open_votes_only(client, board, owner, monkeypatch):
    from governance.models import Vote, VoteKind, VoteStatus

    _all_on(monkeypatch)
    closes = timezone.now() + datetime.timedelta(days=5)
    Vote.objects.create(
        title="Fictional pool hours vote",
        kind=VoteKind.FORMAL,
        status=VoteStatus.OPEN,
        closes_at=closes,
        created_by=board,
    )
    Vote.objects.create(
        title="Fictional draft vote",
        kind=VoteKind.FORMAL,
        status=VoteStatus.DRAFT,
        created_by=board,
    )
    html = _page(client, owner)
    assert "Fictional pool hours vote" in html
    assert "Fictional draft vote" not in html
    # Tenants may not see votes (vote.view): no vote rows for them.
    tenant = _tenant()
    assert "Fictional pool hours vote" not in _page(client, tenant)


def test_projects_and_news_are_short_lists_with_see_all(client, board, owner, monkeypatch):
    from comms.models import Announcement
    from operations.models_options import CapitalProject

    _all_on(monkeypatch)
    for i in range(4):
        CapitalProject.objects.create(
            title=f"Fictional project {i}",
            budget_cents=100_00,
            funding="reserve",
            owner_visible=True,
            created_by=board,
        )
    CapitalProject.objects.create(
        title="Fictional hidden project", budget_cents=100_00, funding="reserve", created_by=board
    )
    with system_access("test"):
        for i in range(4):
            Announcement.objects.create(
                title=f"Fictional news {i}", body="Fictional.", published_by=board
            )
    html = _page(client, owner)
    assert html.count('data-testid="oc-project"') == 3
    assert "Fictional hidden project" not in html
    assert html.count('data-testid="oc-news-row"') == 3
    assert reverse("community_projects") in html and reverse("announcements") in html


def test_places_to_book_have_a_book_link_for_those_who_may_book(client, owner, monkeypatch):
    from community.models import CommonArea, ReservationSettings

    _all_on(monkeypatch)
    with system_access("test"):
        area = CommonArea.objects.create(name="Fictional Pavilion", kind="amenity")
        ReservationSettings.objects.update_or_create(area=area, defaults={"bookable": True})
    html = _page(client, owner)
    assert "Fictional Pavilion" in html
    assert 'data-testid="oc-book"' in html
    auditor = make_member(roles=[Role.AUDITOR])
    html = _page(client, auditor)
    assert "Fictional Pavilion" in html and 'data-testid="oc-book"' not in html


def test_owner_a_sees_nothing_of_owner_bs_home(client, owner, monkeypatch):
    _all_on(monkeypatch)
    other = make_member(lots=[LotFactory(street_address="2 Bravo Way")])
    html = _page(client, owner).split("<main", 1)[-1]
    assert "2 Bravo Way" not in html
    assert _person(other).display_name not in html
    assert "@" not in html


def test_open_votes_are_not_pushed_off_by_scheduled_ones(client, board, owner, monkeypatch):
    """0.81.0 review R-3: votes that have not opened are filtered before the
    card's cut, so five scheduled votes never hide one open now."""
    from governance.models import Vote, VoteKind, VoteStatus

    _all_on(monkeypatch)
    soon = timezone.now() + datetime.timedelta(days=1)
    closes = timezone.now() + datetime.timedelta(days=9)
    for i in range(6):
        Vote.objects.create(
            title=f"Fictional scheduled vote {i}",
            kind=VoteKind.FORMAL,
            status=VoteStatus.OPEN,
            opens_at=soon,
            closes_at=timezone.now() + datetime.timedelta(days=2),
            created_by=board,
        )
    Vote.objects.create(
        title="Fictional open-now vote",
        kind=VoteKind.FORMAL,
        status=VoteStatus.OPEN,
        closes_at=closes,
        created_by=board,
    )
    html = _page(client, owner)
    assert "Fictional open-now vote" in html
    assert "Fictional scheduled vote" not in html


def test_book_shows_only_with_a_home_to_book_for(client, monkeypatch):
    """0.81.0 review R-4: Book appears only where the bookings page would
    offer a form (a lot this person may book for)."""
    from community import reservations
    from community.models import CommonArea, ReservationSettings

    _all_on(monkeypatch)
    owner = make_member(lots=[LotFactory()])
    with system_access("test"):
        area = CommonArea.objects.create(name="Fictional Gazebo", kind="amenity")
        ReservationSettings.objects.update_or_create(area=area, defaults={"bookable": True})
    assert 'data-testid="oc-book"' in _page(client, owner)
    monkeypatch.setattr(reservations, "bookable_lot_ids", lambda actor, rules: set())
    html = _page(client, owner)
    assert "Fictional Gazebo" in html and 'data-testid="oc-book"' not in html


def test_announcements_hidden_on_the_dashboard_stay_hidden_here(client, board, owner, monkeypatch):
    """0.81.0 review R-5."""
    from comms.models import Announcement, AnnouncementDismissal

    _all_on(monkeypatch)
    with system_access("test"):
        kept = Announcement.objects.create(
            title="Fictional kept news", body="Fictional.", published_by=board
        )
        gone = Announcement.objects.create(
            title="Fictional hidden news", body="Fictional.", published_by=board
        )
        AnnouncementDismissal.objects.create(announcement=gone, user=owner)
    html = _page(client, owner)
    assert kept.title in html and gone.title not in html


def test_with_every_card_off_the_page_says_so(client, owner, monkeypatch):
    """0.81.0 review R-6: never a heading with nothing under it."""
    from core import our_community

    _all_on(monkeypatch)
    assert 'data-testid="oc-empty"' not in _page(client, owner)
    keys = ("coming", "say", "committees", "neighbors", "places", "projects", "news")
    monkeypatch.setattr(our_community, "build", lambda *a, **k: dict.fromkeys(keys))
    assert 'data-testid="oc-empty"' in _page(client, owner)


def test_a_committee_reads_as_name_then_one_purpose_line(client, board, owner, monkeypatch):
    """Owner 2026-12-08: the card read as one run-on sentence; 0.89.0 (owner
    2026-12-09): the name, then one short purpose line, and no members."""
    from governance import services as governance
    from governance.models import CommitteeRole

    _all_on(monkeypatch)
    committee = _committee(board)
    chair = make_member(lots=[LotFactory()])
    governance.appoint_committee_member(
        committee, person=_person(chair), role=CommitteeRole.CHAIR, actor=board
    )
    html = _page(client, owner)
    card = html.split('data-testid="oc-committees"', 1)[1].split("</section>", 1)[0]
    row = card.split(f"#committee-{committee.pk}", 1)[1]
    purpose = row.split('data-testid="oc-committee-purpose"', 1)[1].split("</span>", 1)[0]
    assert "Keeps the entrance beds planted." in purpose
    assert 'data-testid="oc-committee-members"' not in card
    assert _person(chair).display_name not in card
