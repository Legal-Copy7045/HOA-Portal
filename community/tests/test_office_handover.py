"""What to change outside the portal when an office changes hands (D-HANDOVER)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community import office_handover
from community.models import Office, OfficeHolding, Role
from community.services import record_office
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db


def _officer(office, start):
    member = make_member(board=True)
    record_office(person=member.person, office=office, start_date=start, actor=SYSTEM)
    return member


def _page(client, viewer, person):
    client.force_login(viewer)
    return client.get(reverse("person_detail", args=[person.pk]))


def test_a_new_treasurers_page_lists_what_to_change_outside(client):
    treasurer = _officer(Office.TREASURER, days_ago(3))
    html = _page(client, make_member(board=True), treasurer.person).content.decode()
    assert "New treasurer: change these outside the portal" in html
    assert "https://www.irs.gov/forms-pubs/about-form-8822-b" in html and "60 days" in html
    assert reverse("bank_signers") in html and "card processor" in html
    assert "Stripe" not in html
    assert "Approve" not in html.split('data-testid="office-handover"')[1].split("</section>")[0]


@pytest.mark.parametrize("office", Office.values)
def test_every_office_has_its_list(office):
    board = make_member(board=True)
    listed = {s["what"].split(":")[0] for s in office_handover.steps(office, board)}
    assert "Hand over the outside logins" in listed
    assert "Name the new officer on the state's next annual report" in listed
    money = "Tell the IRS if its contact person changed" in listed
    assert money == (office in (Office.PRESIDENT, Office.TREASURER))
    sheet = "Ask a system administrator to print a fresh emergency sheet"
    assert (sheet in listed) == (office in (Office.PRESIDENT, Office.SECRETARY))


def test_it_goes_away_after_sixty_days_or_when_the_office_ends():
    board = make_member(board=True)
    member = _officer(Office.SECRETARY, days_ago(60))
    holdings = OfficeHolding.objects.unscoped("test").filter(person=member.person)
    today = timezone.localdate()
    assert len(office_handover.lists_for(holdings, board)) == 1
    tomorrow = today + datetime.timedelta(days=2)
    assert office_handover.lists_for(holdings, board, tomorrow) == []
    holding = holdings.get()
    holding.start_date, holding.end_date = days_ago(5), today  # the last day is the day before
    assert office_handover.lists_for([holding], board) == []


def test_a_further_term_in_the_same_office_brings_no_list():
    board = make_member(board=True)
    person = make_member(board=True).person
    office = Office.SECRETARY
    ended = days_ago(3)
    holding = OfficeHolding(person=person, office=office, start_date=days_ago(400), end_date=ended)
    again = OfficeHolding(person=person, office=office, start_date=ended)
    assert office_handover.lists_for([holding, again], board) == []
    holding.end_date = days_ago(4)  # the last day is the day before: out of office for a day
    assert len(office_handover.lists_for([holding, again], board)) == 1
    holding.end_date = days_ago(90)  # someone else held it in between
    assert len(office_handover.lists_for([holding, again], board)) == 1


def test_a_system_administrator_prints_the_emergency_sheet():
    admin = make_member(board=True, roles=[Role.SYSADMIN])
    listed = {s["what"].split(":")[0] for s in office_handover.steps(Office.SECRETARY, admin)}
    assert "Print a fresh emergency sheet" in listed


def test_a_page_someone_cannot_open_has_no_link():
    owner = make_member(lots=[LotFactory()])
    for step in office_handover.steps(Office.PRESIDENT, owner):
        assert step["outside"] or not step["url"], step


def test_an_owner_never_sees_an_officers_page(client):
    treasurer = _officer(Office.TREASURER, days_ago(3))
    owner = make_member(lots=[LotFactory()])
    assert _page(client, owner, treasurer.person).status_code in (403, 404)
