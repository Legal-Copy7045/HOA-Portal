"""Board -> People: homes and roles columns, the role filter and the person page.

Synthetic data only. Covers an owner, a co-owner, a board officer, a
committee member, a manager, contacts, a tenant and a former owner; the
role filter with its counts and the search; a fixed query count; and
who may open the page.
"""

import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from community import services
from community.models import Account, ContactKind, Office, OwnershipType, Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _poc_seat_rules(settings):
    settings.BOARD_SEAT_SECOND_APPROVAL = False


def _account(lot):
    with system_access("test: account of a lot"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _own(person, lot, kind=OwnershipType.SOLE):
    return services.record_ownership(
        person=person, lot=lot, start_date=days_ago(300), ownership_type=kind, actor=SYSTEM
    )


@pytest.fixture
def community():
    from governance.models import Committee
    from governance.services import appoint_committee_member

    w = {}
    w["lot1"] = LotFactory(street_address="12 Fictional Lane")
    w["lot2"] = LotFactory(street_address="14 Fictional Lane")
    w["lot3"] = LotFactory(street_address="16 Fictional Lane")
    w["lot4"] = LotFactory(street_address="18 Fictional Lane")
    w["board"] = make_member(board=True, lots=[w["lot4"]])  # the viewer
    w["owner"] = PersonFactory(display_name="Avery Owner")
    w["coowner"] = PersonFactory(display_name="Blake Coowner")
    _own(w["owner"], w["lot1"], OwnershipType.JOINT)
    _own(w["coowner"], w["lot1"], OwnershipType.JOINT)
    w["officer"] = make_member(board=True, lots=[w["lot2"]]).person
    services.record_office(
        person=w["officer"], office=Office.TREASURER, start_date=days_ago(100), actor=SYSTEM
    )
    w["committee"] = PersonFactory(display_name="Casey Committee")
    _own(w["committee"], w["lot3"])
    arc = Committee.objects.create(name="ARC", created_by=w["board"])
    appoint_committee_member(arc, person=w["committee"], actor=w["board"])
    w["manager"] = make_member(roles=[Role.MANAGER]).person
    w["authorized"] = PersonFactory(display_name="Dana Authorized")
    w["viewonly"] = PersonFactory(display_name="Emery Viewonly")
    w["tenant"] = PersonFactory(display_name="Finley Tenant")
    for key, kind in (
        ("authorized", ContactKind.AUTHORIZED),
        ("viewonly", ContactKind.VIEW_ONLY),
        ("tenant", ContactKind.TENANT),
    ):
        services.add_account_contact(_account(w["lot1"]), person=w[key], kind=kind, actor=SYSTEM)
    # A sale: the seller of lot 2's neighbour becomes a former owner.
    w["lot5"] = LotFactory(street_address="20 Fictional Lane")
    w["seller"] = PersonFactory(display_name="Gray Seller")
    w["buyer"] = PersonFactory(display_name="Harper Buyer")
    _own(w["seller"], w["lot5"])
    services.transfer_lot(
        w["lot5"], new_owners=[w["buyer"]], transfer_date=days_ago(30), actor=SYSTEM
    )
    return w


def _row(html, name):
    """The table row of one person (the row holding their name)."""
    for row in re.findall(r"<tr>.*?</tr>", html, re.S):
        if f">{name}</a>" in row:
            return row
    raise AssertionError(f"no row for {name}")


def _page(client, user, query=""):
    client.force_login(user)
    response = client.get(reverse("people") + query)
    assert response.status_code == 200
    return response.content.decode()


def test_homes_and_roles_render_for_every_kind_of_person(client, community):
    w = community
    html = _page(client, w["board"])
    assert "<th>Homes</th>" in html and "<th>Roles</th>" in html
    lot1 = reverse("lot_detail", args=[w["lot1"].pk])

    owner = _row(html, "Avery Owner")
    assert f'href="{lot1}">12 Fictional Lane</a>' in owner
    assert 'role-quiet">Owner<' in owner
    assert "role-board" not in owner and "role-neutral" not in owner

    coowner = _row(html, "Blake Coowner")
    assert f'href="{lot1}">12 Fictional Lane</a>' in coowner
    assert 'role-quiet">Owner<' in coowner

    officer = _row(html, w["officer"].display_name)
    assert "14 Fictional Lane</a>" in officer
    assert 'role-board">Board member · Treasurer<' in officer

    committee = _row(html, "Casey Committee")
    assert "16 Fictional Lane</a>" in committee
    assert 'role-board">Committee member · ARC<' in committee

    manager = _row(html, w["manager"].display_name)
    assert 'role-board">Manager<' in manager
    assert "Fictional Lane" not in manager

    for name, home_label, chip in (
        ("Dana Authorized", "Household member", "Household member"),
        ("Emery Viewonly", "Contact (view only)", "View-only contact"),
        ("Finley Tenant", "Tenant", "Tenant"),
    ):
        row = _row(html, name)
        assert f'href="{lot1}">12 Fictional Lane</a> <span class="small muted">{home_label}<' in row
        assert f'role-neutral">{chip}<' in row
        assert "role-quiet" not in row

    seller = _row(html, "Gray Seller")
    assert '20 Fictional Lane</a> <span class="small muted">Former owner<' in seller
    assert 'role-neutral">Former owner<' in seller
    assert "role-quiet" not in seller

    buyer = _row(html, "Harper Buyer")
    assert "20 Fictional Lane</a>" in buyer and "Former owner" not in buyer


def test_subtitle_names_every_kind_of_role(client, community):
    html = _page(client, community["board"])
    assert "Everyone on the register: owners, contacts and tenants" in html


def _names(html):
    body = html[html.index("<tbody>") : html.index("</tbody>")]
    return set(re.findall(r'href="/board/people/\d+/">([^<]+)</a>', body))


def _counts(html):
    nav = html[html.index('data-testid="people-role-filter"') :]
    nav = nav[: nav.index("</nav>")]
    return {label: int(n) for label, n in re.findall(r">([A-Za-z, ]+) \((\d+)\)</a>", nav)}


def test_role_filter_counts_and_results(client, community):
    w = community
    html = _page(client, w["board"])
    counts = _counts(html)
    labels = list(counts)
    assert labels[:2] == ["All", "Other roles"]
    # Board viewer, owner, co-owner, officer, committee, manager, 3 contacts, seller, buyer.
    assert counts["All"] == 11
    assert counts["Owners"] == 6  # viewer, owner, co-owner, officer, committee, buyer
    assert counts["Board"] == 2
    assert counts["Committees"] == 1
    assert counts["Managers and staff"] == 1
    assert counts["Household members, contacts and tenants"] == 3
    assert counts["Former owners"] == 1
    assert counts["Other roles"] == 8  # everyone but the plain owners

    officer = w["officer"].display_name
    assert _names(_page(client, w["board"], "?role=board")) == {
        w["board"].person.display_name,
        officer,
    }
    assert _names(_page(client, w["board"], "?role=contacts")) == {
        "Dana Authorized",
        "Emery Viewonly",
        "Finley Tenant",
    }
    assert _names(_page(client, w["board"], "?role=former")) == {"Gray Seller"}
    assert _names(_page(client, w["board"], "?role=committees")) == {"Casey Committee"}
    assert _names(_page(client, w["board"], "?role=staff")) == {w["manager"].display_name}
    other = _names(_page(client, w["board"], "?role=other"))
    assert "Avery Owner" not in other and "Harper Buyer" not in other
    assert {"Gray Seller", "Finley Tenant", officer} <= other
    # An unknown filter is everyone.
    assert len(_names(_page(client, w["board"], "?role=nonsense"))) == 11


def test_role_filter_combines_with_search(client, community):
    w = community
    html = _page(client, w["board"], "?role=contacts&q=tenant")
    assert _names(html) == {"Finley Tenant"}
    counts = _counts(html)
    assert (
        counts["All"] == 1
        and counts["Household members, contacts and tenants"] == 1
        and counts["Owners"] == 0
    )
    # The search keeps the filter and the filter links keep the search.
    assert '<input type="hidden" name="role" value="contacts">' in html
    assert 'href="?role=owners&amp;q=tenant#results"' in html
    # A home address search with a role.
    assert _names(_page(client, w["board"], "?role=owners&q=12+Fictional")) == {
        "Avery Owner",
        "Blake Coowner",
    }
    # The list stays inside the swap region.
    assert html.index("data-swap-region") < html.index("<tbody>")


def test_query_count_does_not_grow_with_people(client, community):
    w = community
    client.force_login(w["board"])
    url = reverse("people")
    client.get(url)  # warm caches (roles, settings)
    with CaptureQueriesContext(connection) as small:
        client.get(url)
    small_count = len(small)  # read now: the next request clears the query log
    assert small_count
    for i in range(20):
        lot = LotFactory(street_address=f"{100 + i} Extra Fictional Way")
        p = PersonFactory(display_name=f"Extra Person {i}")
        _own(p, lot)
        if i % 3 == 0:
            services.add_account_contact(
                _account(lot), person=PersonFactory(), kind=ContactKind.TENANT, actor=SYSTEM
            )
    client.get(url)
    with CaptureQueriesContext(connection) as large:
        response = client.get(url + "?role=owners")
    assert response.status_code == 200
    # 25 a page since 0.54.0 (WT-023); the filter still matched everyone.
    assert len(_names(response.content.decode())) == 25
    assert response.context["matched"] >= 26
    assert len(large) <= small_count


def test_query_count_ceiling(client, community, django_assert_max_num_queries):
    """With about 20 more people the page makes no more queries than before
    (the base page's menu and My items make the rest, the same on every page)."""
    client.force_login(community["board"])
    url = reverse("people")
    client.get(url)
    with CaptureQueriesContext(connection) as before:
        client.get(url)
    baseline = len(before)  # read now: the next request clears the query log
    assert baseline
    for _ in range(20):
        _own(PersonFactory(), LotFactory())
    client.get(url)  # the role caches are rebuilt once after the changes
    with django_assert_max_num_queries(baseline):
        client.get(url)


def test_homes_and_roles_take_six_queries_for_twenty_people(community, django_assert_num_queries):
    from community import people_list

    for i in range(20):
        lot = LotFactory()
        _own(PersonFactory(), lot)
        if i % 4 == 0:
            services.add_account_contact(
                _account(lot), person=PersonFactory(), kind=ContactKind.AUTHORIZED, actor=SYSTEM
            )
    board = community["board"]
    from core import policy

    policy.roles_for(board)  # the viewer's roles, cached per request
    with django_assert_num_queries(6):
        out = people_list.summaries(board)
    assert len(out) >= 30


def test_person_page_shows_homes_and_roles_near_the_top(client, community):
    w = community
    client.force_login(w["board"])
    for person, expected in (
        (w["owner"], ["12 Fictional Lane</a>", 'role-quiet">Owner<']),
        (w["tenant"], ['<span class="small muted">Tenant<', 'role-neutral">Tenant<']),
        (w["seller"], ['<span class="small muted">Former owner<', 'role-neutral">Former owner<']),
        (w["officer"], ['role-board">Board member · Treasurer<']),
    ):
        html = client.get(reverse("person_detail", args=[person.pk])).content.decode()
        head = html[html.index('data-testid="person-homes"') : html.index('<div class="split">')]
        for bit in expected:
            assert bit in head


@pytest.mark.parametrize("who", ["owner", "tenant", "committee", "manager", "sysadmin", "auditor"])
def test_people_stays_board_only(client, community, who):
    w = community
    if who == "owner":
        user = make_member(lots=[LotFactory()])
    elif who == "tenant":
        user = make_member()
        services.add_account_contact(
            _account(w["lot1"]), person=user.person, kind=ContactKind.TENANT, actor=SYSTEM
        )
    elif who == "committee":
        from governance.models import Committee
        from governance.services import appoint_committee_member

        user = make_member(lots=[LotFactory()])
        appoint_committee_member(
            Committee.objects.get(name="ARC"), person=user.person, actor=w["board"]
        )
    else:
        user = make_member(
            roles=[
                {"manager": Role.MANAGER, "sysadmin": Role.SYSADMIN, "auditor": Role.AUDITOR}[who]
            ]
        )
    client.force_login(user)
    assert client.get(reverse("people")).status_code in (403, 404)
    assert client.get(reverse("people") + "?role=former").status_code in (403, 404)
    detail = client.get(reverse("person_detail", args=[w["seller"].pk]))
    assert detail.status_code in (403, 404)


def test_summaries_are_scoped_to_the_viewer(community):
    """An owner's scope (not the board's) never reaches other homes' people."""
    from community import people_list

    owner = make_member(lots=[LotFactory(street_address="30 Fictional Lane")])
    out = people_list.summaries(owner)
    assert community["seller"].pk not in out
    assert community["tenant"].pk not in out
    assert set(out) == {owner.person.pk}


@pytest.mark.django_db
def test_adding_a_likely_duplicate_warns_first_and_add_anyway_goes_on(client):
    """Owner 2026-12-02: Add a person warns before a duplicate (same email in
    any case, or the same name ignoring case, spacing and "(demo)")."""
    from django.urls import reverse

    from community.models import Person
    from community.tests.factories import make_member
    from core.scoping import system_access

    board = make_member(board=True)
    with system_access("test"):
        existing = Person.objects.create(
            display_name="Casey Juniper (demo)", email="cj@example.org"
        )
        before = Person.objects.count()
    client.force_login(board)
    for data in (
        {"display_name": "casey  juniper", "email": ""},
        {"display_name": "Someone Else", "email": "CJ@example.org"},
    ):
        page = client.post(reverse("people"), data)
        assert page.status_code == 200
        html = page.content.decode()
        assert "Already recorded?" in html
        assert reverse("person_detail", args=[existing.pk]) in html
        with system_access("test"):
            assert Person.objects.count() == before
    response = client.post(
        reverse("people"),
        {"display_name": "Casey Juniper", "email": "", "confirm_duplicate": "1"},
    )
    assert response.status_code == 302
    with system_access("test"):
        assert Person.objects.count() == before + 1
    # A name nobody has goes straight through.
    assert client.post(reverse("people"), {"display_name": "Robin Alder"}).status_code == 302
