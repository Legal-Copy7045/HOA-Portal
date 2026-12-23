"""The Annual Board Letter is one type of board letter (D-LETTER-TYPES, owner
2026-12-22: "Make the annual letter just a type of Board Letter"): one list,
one New letter button with a choice of type, one My items group. Its own
steps, records and permission stay as they were (D128, D-LETTER-SKIP)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import features, policy
from core.my_items import items_for, nav_counts
from core.policy import SYSTEM
from documents.tests.test_board_letters import WORDING, write
from governance import presidents_letter as service
from governance.tests import test_presidents_letter as base
from governance.tests.test_presidents_letter import FY, _publish

# The Annual Board Letter's world, built once for this module too.
letter_world = base.letter_world
w = base.w

pytestmark = pytest.mark.django_db

LIST = "board_letters"


def _rows(page, group):
    return [(r["kind"], r["title"], r["to"], r["status"]) for r in page.context[group]]


def test_the_list_shows_both_types_and_opens_each_on_its_own_page(client, w):
    outside = write(w["pres"], [w["pres"]])
    annual = service.start(FY, actor=w["pres"])
    client.force_login(w["pres"])
    page = client.get(reverse(LIST))
    rows = _rows(page, "open")
    assert (
        "Annual Board Letter",
        f"Annual Board Letter: {FY} in review",
        "Every owner",
        "Checking the facts",
    ) in rows
    assert (
        "To a person or company",
        WORDING["subject"],
        WORDING["recipient_name"],
        "Draft: wording not agreed yet",
    ) in rows
    html = page.content.decode()
    assert f'href="{reverse("presidents_letter", args=[annual.pk])}"' in html
    assert f'href="{reverse("board_letter", args=[outside.pk])}"' in html


def test_a_published_and_a_skipped_year_are_finished_letters(client, w):
    _publish(w, client)
    service.skip_year(FY - 1, reason="Covered in the packet", actor=w["pres"])
    client.force_login(w["pres"])
    page = client.get(reverse(LIST))
    assert not page.context["open"]
    done = {r["title"]: r for r in page.context["done"]}
    assert done[f"Annual Board Letter: {FY} in review"]["status"] == "Published"
    skipped = done[f"No letter for {FY - 1}"]
    assert skipped["status"] == "Not sending this year"
    assert "Covered in the packet" in skipped["detail"]
    # Its line leads to the start page, where the year is sent after all.
    assert skipped["url"] == reverse("presidents_letters") + "#not-sending"
    start = client.get(reverse("presidents_letters")).content.decode()
    assert 'id="not-sending"' in start and "Send it after all" in start


def test_a_started_year_that_is_skipped_can_be_sent_after_all_from_the_start_page(client, w):
    service.start(FY, actor=w["pres"])
    skip = service.skip_year(FY, reason="Covered in the packet", actor=w["pres"])
    [row] = service.list_rows(w["pres"])
    assert row.done and row.at == skip.decided_at
    client.force_login(w["pres"])
    page = client.get(reverse("presidents_letters"))
    assert [s.fiscal_year for s in page.context["skipped"]] == [FY]
    html = page.content.decode()
    assert "It carries on where it was" in html and f"No letter for {FY}<" not in html
    client.post(reverse("presidents_letters"), {"unskip": FY})
    [row] = service.list_rows(w["pres"])
    assert not row.done


def test_the_page_search_still_finds_the_annual_letter(client, w):
    client.force_login(w["pres"])
    html = client.get(reverse("search"), {"q": "annual board letter"}).content.decode()
    assert f'href="{reverse(LIST)}"' in html


def test_new_letter_offers_the_two_types(client, w):
    client.force_login(w["pres"])
    assert client.get(reverse(LIST)).context["new_url"] == reverse("board_letter_new")
    for name in ("board_letter_new", "presidents_letters"):
        html = client.get(reverse(name)).content.decode()
        switch = html.split('data-testid="letter-type"', 1)[1].split("</nav>", 1)[0]
        assert f'href="{reverse("board_letter_new")}"' in switch
        assert f'href="{reverse("presidents_letters")}"' in switch
        assert f'href="{reverse(name)}" aria-current="page"' in switch
        assert switch.count("aria-current") == 1
    # Changing a letter never changes its type.
    letter = write(w["pres"], [w["pres"]])
    html = client.get(reverse("board_letter_edit", args=[letter.pk])).content.decode()
    assert 'data-testid="letter-type"' not in html


def test_the_start_page_says_which_years_are_already_started(client, w):
    letter = service.start(FY, actor=w["pres"])
    client.force_login(w["pres"])
    page = client.get(reverse("presidents_letters"))
    assert {"year": FY, "started": True} in page.context["years"]
    response = client.post(reverse("presidents_letters"), {"fiscal_year": FY})
    assert response["Location"] == reverse("presidents_letter", args=[letter.pk])


def test_with_electronic_signatures_off_only_the_annual_letter_is_offered(client, w):
    write(w["pres"], [w["pres"]])
    service.start(FY, actor=w["pres"])
    features.set_feature("esign", False, actor=SYSTEM)
    client.force_login(w["pres"])
    page = client.get(reverse(LIST))
    assert [r["kind"] for r in page.context["open"]] == ["Annual Board Letter"]
    assert WORDING["subject"] not in page.content.decode()
    assert page.context["new_url"] == reverse("presidents_letters")
    start = client.get(reverse("presidents_letters"))
    assert start.status_code == 200
    assert 'data-testid="letter-type"' not in start.content.decode()


def test_nobody_gains_or_loses_a_letter(client, w):
    """The board and no one else, before and after: each type still answers
    to its own permission."""
    for action in ("letter.manage", "letters.view", "letters.write"):
        assert policy.PERMISSIONS[action] == frozenset({policy.BOARD}), action
    write(w["pres"], [w["pres"]])
    service.start(FY, actor=w["pres"])
    others = [w["owner_a"]] + [
        make_member(roles=[r]) for r in (Role.MANAGER, Role.AUDITOR, Role.SYSADMIN)
    ]
    for user in others:
        assert service.list_rows(user) == []
        client.force_login(user)
        assert client.get(reverse(LIST)).status_code == 404
        assert client.get(reverse("presidents_letters")).status_code in (403, 404)


def test_my_items_groups_the_annual_letter_with_the_board_letters(w):
    [item] = [i for i in items_for(w["pres"]) if "Annual Board Letter" in i.title]
    assert item.title == f"Write the Annual Board Letter for {FY}"
    assert item.area == "Board letters" and item.nav == "board_letters"
    assert item.url == reverse("presidents_letters")
    assert nav_counts(w["pres"]).get("board_letters") == 1
