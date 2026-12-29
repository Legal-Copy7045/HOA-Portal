"""0.89.0: a mailing's Paper mail page reads every letter's address inputs
(profile, an address typed before D44, whether they left the home) for all
letters at once, so its query count does not grow with the number of homes
(it was four queries per letter). Fixed data, frozen date; the page is
measured on the second visit, as core/tests/test_query_budget.py does."""

import datetime

import pytest
import time_machine
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from comms import papermail
from community import services
from community.models import ContactProfile, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.UTC)
# Measured 199 (board) and 93 (manager) when set (before: +4 per letter).
# +1 for the board (D-COMBINE, 2026-12-12): which combined mailing, if any,
# carries this one (one query, not per letter).
# +4 for the board (0.101.0, PR 144): My items for write-offs, opening
# corrections, estimates and contracts waiting for a board member.
# 0.108.0 board +1: the sole board member's banner reads which passkeys and apps
# still exist (EXP-003, core.fresh_mfa._current_ids), once per request.
# 0.116.0 board +1: My items reads whether a closed year's Annual Board Letter is
# skipped (D-LETTER-SKIP), only when it would ask for the letter.
# 0.134.0 board +1: My items reads delivery requests waiting for a board member
# (D-NOLOGIN, community.delivery_requests.board_items), once per request.
# 0.137.0 board +1: My items reads open refund requests (D-REFUND-REQUEST), one query.
# 0.141.0 board +1 (D-AMEND): My items reads the open amendment ballots once.
# D-INSPECT board and manager +1: My items reads the inspection plans this
# person records (operations.inspections.my_items), once per request.
# D-LETTERS board +1: My items reads the board letters waiting on this
# person (documents.board_letters.my_items), once per request.
# 0.152.0 board +2: My items' Set up payments entry costs 2 queries per request,
# never per letter (215 with D-LETTERS above).
# 0.164.0 both +1: whether a failed send may have left a letter with the service.
# 0.165.0 board +1: My items reads the newest printed emergency sheet (D-EMERGENCY-SHEET).
# D-BILL-READER both +1: the Invoices count includes uploaded bills not yet entered.
# D-SERVICE-INVOICES board +1: My items asks whether the board chose to enter a service's bills.
# D-SERVICE-TOPUPS and D-AUTOMATIONS board +1 each: My items reads the top-up rules and the
# automations waiting for another board member, once per request.
# D-MEETING-PREP manager +1: which automations are on. D-NOTICE-AUTO +1: whether the board
# ever let the portal send its standard notices.
# D-SWEEP-MONEY board +1: My items asks whether opening balances are still to be recorded.
# D-REACH both +1: whether the mailing was mailed, so that a mailed letter keeps its names.
# D-FAILED-WORK board +1: My items asks for work the portal could not finish.
# Part 40 manager +1: My items asks which quotes wait (#592).
# 0.220.0 +1: My items reads the letters the board mails itself (a denial or a notice of a
# transfer that could not be emailed).
# 0.229.0 board +1: an approved transfer to the reserve still waiting for the bank.
BUDGET = {"board": 226, "manager": 104}


@pytest.fixture(autouse=True)
def frozen():
    with time_machine.travel(NOW, tick=False):
        yield


def _homes(n, start):
    for i in range(n):
        lot = LotFactory(street_address=f"{start + i} Query Lane")
        make_member(lots=[lot], mfa=False)


def _mailing(actor):
    return papermail.create_mailing(
        actor=actor,
        defaults=papermail.source_defaults(),
        subject="Pool opening (test)",
        body="The pool opens on Saturday.",
        groups=papermail.who_gets_paper(),
    )


def _count(client, url) -> int:
    client.get(url)  # the first visit of the session: setup, zones
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(url).status_code == 200
    return len(ctx.captured_queries)


@pytest.mark.parametrize("role", ["board", "manager"])
def test_a_mailings_page_does_not_grow_with_the_homes(client, role):
    board = make_member(board=True, lots=[LotFactory(street_address="1 Query Lane")])
    reader = board if role == "board" else make_member(roles=[Role.MANAGER])
    _homes(3, 10)
    few = _mailing(board)
    _homes(6, 20)
    more = _mailing(board)
    client.force_login(reader)
    small = _count(client, reverse("paper_mail_detail", args=[few.pk]))
    large = _count(client, reverse("paper_mail_detail", args=[more.pk]))
    assert large == small, (small, large)
    assert large <= BUDGET[role], large


def test_the_batched_addresses_match_one_by_one():
    """The same address for every kind of person: the home's, a structured
    address, one typed before D44, and a former owner with none of their own
    (never the home they sold)."""
    lots = [LotFactory(street_address=f"{n} Query Lane") for n in (31, 32, 33, 34)]
    home, structured, typed, sold = (make_member(lots=[lot]) for lot in lots)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=structured.person,
            defaults={
                "mail_to_home": False,
                "mail_street": "5 New Place",
                "mail_city": "Exampletown",
                "mail_state": "PA",
                "mail_zip": "19001",
            },
        )
        ContactProfile.objects.update_or_create(
            person=typed.person, defaults={"mailing_address": "PO Box 12\nExampletown, PA 19001"}
        )
    groups = [
        {"lot": lot.pk, "people": [user.person.pk]}
        for lot, user in zip(lots, (home, structured, typed, sold), strict=True)
    ]
    buyer = make_member()
    from core.policy import SYSTEM

    services.transfer_lot(
        lots[3],
        new_owners=[buyer.person],
        transfer_date=NOW.date(),
        contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
        actor=SYSTEM,
    )
    letters = services.paper_mail_letters(groups)
    with system_access("test"):
        for letter, user, lot in zip(letters, (home, structured, typed, sold), lots, strict=True):
            one, _source = services.postal_address(user.person, lot)
            assert letter["address"] == one.strip()
    assert "5 New Place" in letters[1]["address"] and "PO Box 12" in letters[2]["address"]
    assert letters[3]["address"] == ""  # never the sold home
