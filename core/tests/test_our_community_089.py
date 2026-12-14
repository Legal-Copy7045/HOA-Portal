"""Our community and About the community are one page (0.89.0, owner request
2026-12-09).

- One address: /community/our-community/ keeps; /community-info/ redirects
  there permanently with its query string.
- The hub's two tiles are cards: Board and committees (the Board first, then
  every active committee, each a link to its page, no members and no message
  button) and Neighbor directory (the owner directory, a count only). Each
  card only for the roles that may open its page.
- Board and committees lists each current board member with their office,
  their photo only where ``profile_photo.can_view`` allows it (else initials)
  and their contact details only as they share them in the directory, for
  viewers who may open it. A board seat grants no extra disclosure.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from community.models import BoardSeat, ContactProfile, Office, OfficeHolding, Person
from community.tests.factories import LotFactory, make_member
from core import features, navigation
from core.scoping import system_access
from core.tests.test_nav_streamline import menu, role_users
from core.tests.test_our_community import _all_on, _committee, _tenant

pytestmark = pytest.mark.django_db

EMAIL = "board-member-089@example.test"
PHONE = "555-0189"


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="10 Fictional Lane")])


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="20 Fictional Lane")])


def _person(user) -> Person:
    with system_access("test"):
        return Person.objects.get(user=user)


def _profile(user, **fields) -> ContactProfile:
    person = _person(user)
    with system_access("test"):
        if "email" in fields:
            Person.objects.filter(pk=person.pk).update(email=fields.pop("email"))
        profile, _ = ContactProfile.objects.update_or_create(person=person, defaults=fields)
    return profile


def _office(user, office=Office.TREASURER):
    with system_access("test"):
        OfficeHolding.objects.create(
            person=_person(user), office=office, start_date=datetime.date(2026, 1, 1)
        )


def _board_card(html: str) -> str:
    return html.split('aria-labelledby="board-h"', 1)[1].split("</section>", 1)[0]


def _page(client, user, name="board_and_committees") -> str:
    client.force_login(user)
    response = client.get(reverse(name))
    assert response.status_code == 200
    return response.content.decode()


# --- One page, one address ---------------------------------------------------------


def test_the_old_address_redirects_permanently_keeping_the_query(client, owner):
    client.force_login(owner)
    response = client.get("/community-info/?tab=board&x=1")
    assert response.status_code == 301
    assert response["Location"] == reverse("our_community") + "?tab=board&x=1"
    bare = client.get(reverse("community_info"))
    assert bare.status_code == 301 and bare["Location"] == reverse("our_community")


def test_the_old_address_asks_anonymous_visitors_to_sign_in(client):
    response = client.get(reverse("community_info"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_the_old_address_refuses_a_former_owner_as_the_page_does(client, board):
    client.force_login(role_users(board)["former_owner"])
    assert client.get(reverse("community_info")).status_code in (403, 404)


def test_one_menu_entry_for_every_role(client, board):
    for role, user in role_users(board).items():
        labels = [label for items in menu(client, user).values() for label in items]
        assert "About the community" not in labels, role
        assert labels.count("Our community") <= 1, role
    assert "community_info" not in navigation.HUBS
    for _title, names in navigation.OWNER_GROUPS:
        assert "community_info" not in names


def test_the_cards_pages_mark_our_community_current(client, owner):
    client.force_login(owner)
    for name in ("board_and_committees", "directory"):
        sections = client.get(reverse(name)).context["nav"]["sections"]
        current = [i["label"] for s in sections for i in s["items"] if i.get("current")]
        assert current == ["Our community"], name


def test_the_crumbs_lead_back_to_our_community(client, owner):
    for name in ("board_and_committees", "directory"):
        html = _page(client, owner, name)
        crumbs = html.split('aria-label="Breadcrumb">', 1)[1].split("</nav>", 1)[0]
        assert f'href="{reverse("our_community")}"' in crumbs, name


# --- The merged page's cards by role -------------------------------------------------


@pytest.mark.parametrize(
    "who, board_card, directory_card",
    [
        ("owner", True, True),
        ("authorized", True, False),
        ("view_only", True, False),
        ("tenant", True, False),
        ("board", True, True),
        ("manager", True, True),
        ("auditor", True, False),
    ],
)
def test_each_card_only_for_roles_that_may_open_its_page(
    client, board, monkeypatch, who, board_card, directory_card
):
    from core import policy

    _all_on(monkeypatch)
    user = role_users(board)[who]
    html = _page(client, user, "our_community")
    assert ('data-testid="oc-committees"' in html) is board_card
    assert ('data-testid="oc-neighbors"' in html) is directory_card
    # The card follows the page's own permission, nothing else.
    assert policy.can(user, "directory.view") is directory_card
    if directory_card:
        assert reverse("directory") in html
        assert client.get(reverse("directory")).status_code == 200
    else:
        assert client.get(reverse("directory")).status_code in (403, 404)


def test_the_directory_card_follows_its_switch(client, owner, monkeypatch):
    _all_on(monkeypatch, off={"directory"})
    html = _page(client, owner, "our_community")
    assert 'data-testid="oc-neighbors"' not in html
    assert 'data-testid="oc-committees"' in html


def test_the_neighbor_directory_card_keeps_its_count_and_note(client, owner, monkeypatch):
    _all_on(monkeypatch)
    _profile(owner, in_directory=True)
    html = _page(client, owner, "our_community")
    card = html.split('data-testid="oc-neighbors"', 1)[1].split("</section>", 1)[0]
    assert "<h2" in card and "Neighbor directory</h2>" in card
    assert "1 neighbor shares their contact details" in card
    assert "You choose whether to be listed on your profile." in card
    assert f'href="{reverse("directory")}"' in card


# --- Board and committees card -------------------------------------------------------


def test_board_and_committees_card_lists_board_then_committees(client, board, owner, monkeypatch):
    _all_on(monkeypatch)
    member = make_member(lots=[LotFactory()])
    garden = _committee(board, member=member)
    social = _committee(board, name="Fictional Social Club")
    html = _page(client, owner, "our_community")
    card = html.split('data-testid="oc-committees"', 1)[1].split("</section>", 1)[0]
    assert "Board and committees</h2>" in card
    rows = card.split('data-testid="oc-committee"')[1:]
    assert len(rows) == 3
    page = reverse("board_and_committees")
    assert "Board of directors" in rows[0] and f'href="{page}#board-h"' in rows[0]
    names = rows[1:]
    assert any(garden.name in r for r in names) and any(social.name in r for r in names)
    # Owner A sits on neither: each committee links to its part of the page.
    assert f'href="{page}#committee-{garden.pk}"' in card
    assert reverse("committee_detail", args=[garden.pk]) not in card
    # No members and no message button.
    assert _person(member).display_name not in card
    assert "Members:" not in card
    assert "Message the committee" not in card and "oc-message-committee" not in card
    assert "<form" not in card
    # The footer goes to Board and committees.
    assert card.rstrip().endswith("</a>") and f'class="see-all-link" href="{page}"' in card
    # A member gets the link into its space.
    mine = _page(client, member, "our_community")
    assert reverse("committee_detail", args=[garden.pk]) in mine


def test_no_message_button_even_for_a_social_committee(client, board, owner, monkeypatch):
    from governance.models import Committee, CommitteeKind

    _all_on(monkeypatch)
    committee = _committee(board, name="Fictional Social Club")
    Committee.objects.filter(pk=committee.pk).update(kind=CommitteeKind.SOCIAL)
    html = _page(client, owner, "our_community")
    assert reverse("committee_conversation_start", args=[committee.pk]) not in html


def test_with_committees_off_the_card_still_lists_the_board(client, board, owner, monkeypatch):
    _all_on(monkeypatch, off={"committees"})
    _committee(board)
    html = _page(client, owner, "our_community")
    card = html.split('data-testid="oc-committees"', 1)[1].split("</section>", 1)[0]
    assert "Board of directors" in card and "Fictional Garden Club" not in card


def test_the_purpose_is_one_short_line(client, board, owner, monkeypatch):
    from governance.models import Committee

    _all_on(monkeypatch)
    committee = _committee(board)
    Committee.objects.filter(pk=committee.pk).update(purpose="Fictional purpose. " * 20)
    html = _page(client, owner, "our_community")
    purpose = html.split(f"#committee-{committee.pk}", 1)[1]
    purpose = purpose.split('data-testid="oc-committee-purpose">', 1)[1].split("</span>", 1)[0]
    assert len(purpose) <= 90 and purpose.endswith("…")


# --- The Board page: office, photo, shared contacts ----------------------------------


def test_each_board_member_shows_with_their_office_and_initials(client, board, owner):
    _office(board)
    html = _board_card(_page(client, owner))
    name = _person(board).display_name
    assert name in html
    assert 'data-testid="board-office">Treasurer<' in html
    assert 'data-testid="board-initials"' in html
    assert 'data-testid="board-photo"' not in html


def test_shared_contacts_and_photo_show_to_a_directory_viewer(client, board, owner):
    _profile(
        board,
        email=EMAIL,
        phone=PHONE,
        in_directory=True,
        directory_show_email=True,
        directory_show_phone=True,
        directory_show_photo=True,
        photo="photos/fictional-board-member",
    )
    html = _board_card(_page(client, owner))
    assert EMAIL in html and "0189" in html
    assert "10 Fictional Lane" in html
    assert reverse("profile_photo", args=[_person(board).pk]) in html
    assert 'data-testid="board-initials"' not in html


def test_unshared_email_and_phone_never_show(client, board, owner):
    _profile(board, email=EMAIL, phone=PHONE, in_directory=True, photo="photos/fictional-x")
    html = _page(client, owner)
    assert EMAIL not in html and "0189" not in html
    assert 'data-testid="board-email"' not in html and 'data-testid="board-phone"' not in html
    # Not shown in the directory: initials, no photo.
    assert reverse("profile_photo", args=[_person(board).pk]) not in html
    assert 'data-testid="board-initials"' in html


def test_nothing_shows_for_a_board_member_not_in_the_directory(client, board, owner):
    _profile(
        board,
        email=EMAIL,
        phone=PHONE,
        in_directory=False,
        directory_show_email=True,
        directory_show_phone=True,
        directory_show_photo=True,
        photo="photos/fictional-y",
    )
    html = _page(client, owner)
    for secret in (EMAIL, "0189", "10 Fictional Lane"):
        assert secret not in html
    assert reverse("profile_photo", args=[_person(board).pk]) not in html


def test_the_photo_not_shown_in_the_directory_stays_initials(client, board, owner):
    _profile(
        board,
        email=EMAIL,
        in_directory=True,
        directory_show_email=True,
        directory_show_photo=False,
        photo="photos/fictional-z",
    )
    html = _board_card(_page(client, owner))
    assert EMAIL in html
    assert reverse("profile_photo", args=[_person(board).pk]) not in html
    assert 'data-testid="board-initials"' in html


def test_directory_switched_off_hides_contacts_and_photo(client, board, owner):
    _profile(
        board,
        email=EMAIL,
        phone=PHONE,
        in_directory=True,
        directory_show_email=True,
        directory_show_phone=True,
        directory_show_photo=True,
        photo="photos/fictional-w",
    )
    features.set_feature("directory", False, actor=board)
    html = _page(client, owner)
    for secret in (EMAIL, "0189", "10 Fictional Lane"):
        assert secret not in html
    assert reverse("profile_photo", args=[_person(board).pk]) not in html
    # The board member still sees their own photo (as on My profile).
    assert reverse("profile_photo", args=[_person(board).pk]) in _page(client, board)


@pytest.mark.parametrize("who", ["tenant", "authorized", "view_only", "auditor"])
def test_viewers_who_may_not_open_the_directory_get_names_and_offices_only(client, board, who):
    _office(board, Office.PRESIDENT)
    _profile(
        board,
        email=EMAIL,
        phone=PHONE,
        in_directory=True,
        directory_show_email=True,
        directory_show_phone=True,
        directory_show_photo=True,
        photo="photos/fictional-v",
    )
    html = _page(client, role_users(board)[who])
    card = _board_card(html)
    assert _person(board).display_name in card and "President" in card
    for secret in (EMAIL, "0189", "10 Fictional Lane"):
        assert secret not in html, who
    assert reverse("profile_photo", args=[_person(board).pk]) not in html


def test_a_board_seat_grants_no_extra_disclosure(client, board, owner):
    """A board member viewing another board member sees only what the
    directory shares, like any owner."""
    other = make_member(board=True, lots=[LotFactory(street_address="30 Fictional Lane")])
    _profile(other, email="other-089@example.test", phone="555-0190", in_directory=False)
    html = _page(client, board)
    assert "other-089@example.test" not in html and "0190" not in html
    assert "30 Fictional Lane" not in html


def test_former_board_members_are_not_shown(client, board, owner):
    former = make_member(board=True, lots=[LotFactory()])
    name = _person(former).display_name
    assert name in _board_card(_page(client, owner))
    from community import services
    from core.policy import SYSTEM

    with system_access("test"):
        seat = BoardSeat.objects.get(person=_person(former))
    services.end_board_seat(seat, reason="resigned", actor=SYSTEM)
    assert name not in _board_card(_page(client, owner))


def test_owner_a_never_sees_owner_bs_unshared_details(client, owner):
    """Cross-owner: owner B on the board, sharing nothing; owner A sees B's
    name and office only, and B's photo address is refused to A."""
    owner_b = make_member(board=True, lots=[LotFactory(street_address="2 Bravo Way")])
    # 0.108: listed unless hidden; B hides their details.
    _profile(
        owner_b,
        email="bravo-089@example.test",
        phone="555-0191",
        photo="photos/fict-b",
        in_directory=False,
    )
    html = _page(client, owner)
    assert _person(owner_b).display_name in _board_card(html)
    for secret in ("bravo-089@example.test", "0191", "2 Bravo Way"):
        assert secret not in html
    response = client.get(reverse("profile_photo", args=[_person(owner_b).pk]))
    assert response.status_code == 404


def test_a_tenant_sees_the_board_page_without_contacts(client, board):
    tenant = _tenant()
    _profile(board, email=EMAIL, in_directory=True, directory_show_email=True)
    html = _page(client, tenant)
    assert _person(board).display_name in html and EMAIL not in html
