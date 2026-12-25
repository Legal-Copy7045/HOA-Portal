"""Events, 0.77.0 (owner 2026-12-05, Monday list items 9 to 14).

* RSVP for the household: the people with logins who share a home's account
  (owners on the deed and household members; a home's tenants on their
  own side) answer for each other and may change it back; the other adult
  is emailed; counts of people not in the portal are numbers only; totals
  are people; a head count per household for the committee and the board,
  printed. Nobody answers for another household.
* "What to bring" as a table (Item | Requested | Quantity | Person) with a
  "remaining" row and a printed "Who's bringing what".
* The committee's settings in a side card are one column; the spending
  banner and the event form's items box are gone.

Fictional data only.
"""

from __future__ import annotations

import datetime
import html
import re
from pathlib import Path
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import rsvp, social
from comms import services as comms
from comms.models import BringItem, Event, EventRsvp, EventRsvpHousehold
from community import services as community
from community.models import Account, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from governance import committee_settings as cs
from governance import services as gov
from governance.models import CommitteeKind

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]


def _rename(user, name):
    with system_access("test"):
        user.person.display_name = name
        user.person.save()


def _contact(lot, kind, name):
    account = Account.objects.unscoped("t").get(lot=lot, closed_on__isnull=True)
    user = make_member()
    community.add_account_contact(account, person=user.person, kind=kind, actor=SYSTEM)
    _rename(user, name)
    return user


@pytest.fixture
def h():
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    board = make_member(board=True)
    pat = make_member(lots=[lot_a], email="pat@example.com")
    jamie = make_member(lots=[lot_a], email="jamie@example.com")
    bob = make_member(lots=[lot_b], email="bob@example.com")
    for user, name in ((pat, "Pat Fictional"), (jamie, "Jamie Fictional"), (bob, "Bob Fictional")):
        _rename(user, name)
    sam = _contact(lot_a, "authorized", "Sam Fictional")
    viewer = _contact(lot_a, "view_only", "Vic Fictional")
    tia = _contact(lot_a, "tenant", "Tia Fictional")
    ted = _contact(lot_a, "tenant", "Ted Fictional")
    event = comms.create_event(
        title="Winter Social",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=board,
    )
    rsvp.save_settings(event, enabled=True, actor=board)
    event.refresh_from_db()
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "pat": pat,
        "jamie": jamie,
        "sam": sam,
        "viewer": viewer,
        "tia": tia,
        "ted": ted,
        "bob": bob,
        "event": event,
    }


def _key(lot, tenant=False):
    return rsvp.household_key(lot.pk, tenant)


def _row(event, user):
    return EventRsvp.objects.unscoped("t").filter(event=event, person=user.person).first()


def _post(client, h, data):
    return client.post(reverse("event_rsvp", args=[h["event"].pk]), data)


# --- Who is in a household ------------------------------------------------------------------


def test_the_owners_side_is_the_deed_and_authorized_contacts_with_logins(h):
    (home,) = rsvp.households_for(h["pat"], h["event"])
    assert home.key == _key(h["lot_a"]) and home.label == "1 Alpha Way"
    names = [m.name for m in home.answering]
    assert names[0] == "Pat Fictional"  # yourself first
    assert set(names) == {"Pat Fictional", "Jamie Fictional", "Sam Fictional"}
    # A view-only contact cannot RSVP; the tenants are their own household.
    assert "Vic Fictional" not in names and "Tia Fictional" not in names


def test_the_tenants_are_their_own_household(h):
    (home,) = rsvp.households_for(h["tia"], h["event"])
    assert home.key == _key(h["lot_a"], tenant=True) and home.label == "1 Alpha Way (tenants)"
    assert {m.name for m in home.answering} == {"Tia Fictional", "Ted Fictional"}
    assert rsvp.households_for(h["viewer"], h["event"]) == []


def test_a_former_owner_leaves_the_household(h):
    ownership = (
        h["jamie"].person.ownerships.model.objects.unscoped("t").get(person=h["jamie"].person)
    )
    community.end_ownership(ownership, end_date=days_ago(1), actor=SYSTEM)
    (home,) = rsvp.households_for(h["pat"], h["event"])
    assert "Jamie Fictional" not in {m.name for m in home.answering}
    with pytest.raises(PermissionDenied):
        rsvp.save_household(
            h["event"],
            household=_key(h["lot_a"]),
            answers={h["jamie"].person.pk: "going"},
            actor=h["pat"],
        )
    assert _row(h["event"], h["jamie"]) is None


# --- Answering for the household -------------------------------------------------------------


def test_one_adult_answers_for_both_and_the_other_is_emailed(
    client, h, django_capture_on_commit_callbacks
):
    e = h["event"]
    mail.outbox.clear()
    client.force_login(h["pat"])
    with django_capture_on_commit_callbacks(execute=True):
        response = _post(
            client,
            h,
            {
                "household": _key(h["lot_a"]),
                "answer": "going",
                f"answer_{h['jamie'].person.pk}": "going",
                "adults": "1",
                "kids": "2",
                "under5": "1",
            },
        )
    assert response.status_code == 302
    assert _row(e, h["pat"]).answer == "going" and _row(e, h["jamie"]).answer == "going"
    assert _row(e, h["jamie"]).changed_by == h["pat"]
    assert _row(e, h["sam"]) is None  # not answered for: stays unanswered
    counts = rsvp.counts(e)
    assert (counts["going"], counts["adults"], counts["kids"], counts["under5"]) == (6, 3, 2, 1)
    # Jamie is told who changed it and to what; Pat (who did it) is not.
    (message,) = [m for m in mail.outbox if "Your RSVP" in m.subject]
    assert message.to == ["jamie@example.com"]
    assert "Pat from your household changed your RSVP for Winter Social to Going." in message.body
    # Jamie sees it, who changed it last, and changes Pat's answer back.
    client.force_login(h["jamie"])
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    assert "Last changed by Pat Fictional" in page
    assert "Save our RSVP" in page and "Cancel our RSVP" in page
    assert f'name="answer_{h["pat"].person.pk}"' in page
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _post(
            client,
            h,
            {
                "household": _key(h["lot_a"]),
                "answer": "going",
                f"answer_{h['pat'].person.pk}": "maybe",
                "adults": "1",
                "kids": "2",
                "under5": "1",
            },
        )
    assert _row(e, h["pat"]).answer == "maybe" and _row(e, h["pat"]).changed_by == h["jamie"]
    assert [m.to for m in mail.outbox if "Your RSVP" in m.subject] == [["pat@example.com"]]


def test_tenants_answer_for_each_other_the_same_way(client, h):
    client.force_login(h["tia"])
    _post(
        client,
        h,
        {
            "household": _key(h["lot_a"], tenant=True),
            "answer": "going",
            f"answer_{h['ted'].person.pk}": "not_going",
        },
    )
    assert _row(h["event"], h["tia"]).answer == "going"
    assert _row(h["event"], h["ted"]).answer == "not_going"


@pytest.mark.parametrize(
    "who, household, other",
    [
        ("pat", "b", "bob"),  # another home's owner
        ("pat", "a", "bob"),  # own home, but naming someone from another
        ("pat", "a", "tia"),  # the owner cannot answer for the home's tenants
        ("pat", "at", "tia"),  # nor through the tenants' side of their own home
        ("tia", "a", "pat"),  # a tenant cannot answer for the owners
        ("tia", "at", "pat"),
        ("bob", "a", "pat"),
        ("pat", "a", "viewer"),  # a view-only contact cannot RSVP at all
    ],
)
def test_nobody_answers_for_another_household(client, h, who, household, other):
    keys = {"a": _key(h["lot_a"]), "at": _key(h["lot_a"], True), "b": _key(h["lot_b"])}
    client.force_login(h[who])
    response = _post(
        client,
        h,
        {"household": keys[household], f"answer_{h[other].person.pk}": "going", "adults": "3"},
    )
    assert response.status_code == 404
    assert not EventRsvp.objects.unscoped("t").exists()
    assert not EventRsvpHousehold.objects.unscoped("t").exists()
    with pytest.raises(PermissionDenied):
        rsvp.save_household(
            h["event"],
            household=keys[household],
            answers={h[other].person.pk: "going"},
            actor=h[who],
        )


def test_a_household_key_that_is_not_a_key_is_404(client, h):
    client.force_login(h["pat"])
    for bad in ("x", "1-q", "../1-o", "99999-o"):
        response = _post(client, h, {"household": bad, "answer": "going"})
        assert response.status_code == 404, bad
    response = _post(client, h, {"household": _key(h["lot_a"]), "answer_abc": "going"})
    assert response.status_code == 404
    assert not EventRsvp.objects.unscoped("t").exists()


def test_a_view_only_contact_and_a_former_owner_cannot_answer(client, h):
    client.force_login(h["viewer"])
    assert _post(client, h, {"answer": "going"}).status_code in (403, 404)
    seller = make_member(lots=[LotFactory()])
    ownership = seller.person.ownerships.model.objects.unscoped("t").get(person=seller.person)
    community.end_ownership(ownership, end_date=days_ago(1), actor=SYSTEM)
    client.force_login(seller)
    assert _post(client, h, {"answer": "going"}).status_code in (403, 404)
    assert not EventRsvp.objects.unscoped("t").exists()


def test_a_household_member_who_cannot_see_the_event_is_not_offered(h):
    """A committee-only event: only the committee's members see it, so the
    other adult (no member) is neither listed nor answerable."""
    committee = gov.create_committee(name="Garden", actor=h["board"])
    gov.appoint_committee_member(committee, person=h["pat"].person, actor=h["board"])
    private = comms.create_event(
        title="Garden plan",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        committee=committee,
        actor=h["pat"],
    )
    rsvp.save_settings(private, enabled=True, actor=h["board"])
    (home,) = rsvp.households_for(h["pat"], private)
    assert [m.name for m in home.answering] == ["Pat Fictional"]
    with pytest.raises(PermissionDenied):
        rsvp.save_household(
            private,
            household=home.key,
            answers={h["jamie"].person.pk: "going"},
            actor=h["pat"],
        )


def test_counts_are_numbers_from_0_to_20_only(h):
    for bad in ("-1", "21", "two", "1.5"):
        with pytest.raises(rsvp.RsvpError, match="from 0 to 20"):
            rsvp.save_household(
                h["event"],
                household=_key(h["lot_a"]),
                answers={h["pat"].person.pk: "going"},
                kids=bad,
                actor=h["pat"],
            )
    with pytest.raises(rsvp.RsvpError, match="Choose Going"):
        rsvp.save_household(
            h["event"],
            household=_key(h["lot_a"]),
            answers={h["pat"].person.pk: "sometimes"},
            actor=h["pat"],
        )
    assert not EventRsvp.objects.unscoped("t").exists()


def test_capacity_counts_people_and_the_households_extras(h):
    e = rsvp.save_settings(h["event"], enabled=True, cap=4, actor=h["board"])
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "going"},
        adults=1,
        kids=1,
        under5=1,
        actor=h["pat"],
    )
    assert rsvp.counts(e)["places_left"] == 0
    with pytest.raises(rsvp.RsvpError, match="full"):
        rsvp.answer(e, answer="going", actor=h["bob"])
    with pytest.raises(
        rsvp.RsvpError, match="Only 4 places left, counting everyone in your household"
    ):
        rsvp.save_household(
            e,
            household=_key(h["lot_a"]),
            answers={h["jamie"].person.pk: "going"},
            adults=1,
            kids=1,
            under5=1,
            actor=h["pat"],
        )
    assert _row(e, h["jamie"]) is None  # the refusal changed nothing
    # Fewer people is always allowed; then there is room again.
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={},
        adults=0,
        kids=1,
        under5=1,
        actor=h["pat"],
    )
    rsvp.answer(e, answer="going", actor=h["bob"])
    assert rsvp.counts(e)["going"] == 4


def test_extras_count_with_maybe_and_not_with_not_going(h):
    e = h["event"]
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "maybe"},
        kids=2,
        actor=h["pat"],
    )
    counts = rsvp.counts(e)
    assert (counts["going"], counts["maybe"]) == (0, 3)
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "not_going"},
        kids=2,
        actor=h["pat"],
    )
    counts = rsvp.counts(e)
    assert (counts["going"], counts["maybe"], counts["not_going"]) == (0, 0, 1)


def test_cancel_our_rsvp_sets_everyone_not_going_and_zero_counts(client, h):
    e = h["event"]
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "going", h["jamie"].person.pk: "going"},
        adults=2,
        actor=h["pat"],
    )
    client.force_login(h["jamie"])
    response = _post(client, h, {"household": _key(h["lot_a"]), "cancel": "1"})
    assert response.status_code == 302
    assert {_row(e, h["pat"]).answer, _row(e, h["jamie"]).answer} == {"not_going"}
    extras = EventRsvpHousehold.objects.unscoped("t").get(event=e)
    assert extras.people == 0 and rsvp.counts(e)["going"] == 0


def test_answers_from_before_become_the_persons_own_row_with_zero_counts(client, h):
    """The migration adds nothing: an answer from before 0.77.0 is that
    person's own row (no household, no counts). Its guests show as "Adults
    and teens" on the form and move into the household's counts on save."""
    e = h["event"]
    rsvp.save_settings(e, enabled=True, max_guests=2, actor=h["board"])
    rsvp.answer(e, answer="going", guests=2, actor=h["pat"])
    row = _row(e, h["pat"])
    assert row.household_lot is None and not EventRsvpHousehold.objects.unscoped("t").exists()
    assert rsvp.counts(e)["going"] == 3
    client.force_login(h["pat"])
    page = client.get(reverse("event_detail", args=[e.pk])).content.decode()
    assert re.search(r'name="adults" value="2"', page)
    _post(client, h, {"household": _key(h["lot_a"]), "answer": "going", "adults": "2"})
    row.refresh_from_db()
    assert row.guests == 0 and row.household_lot == h["lot_a"]
    assert rsvp.counts(e)["going"] == 3


def test_audit_carries_counts_only(h):
    rsvp.save_household(
        h["event"],
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "going", h["jamie"].person.pk: "maybe"},
        kids=1,
        actor=h["pat"],
    )
    event = AuditEvent.objects.get(action="event.rsvp_household_saved")
    assert event.metadata == {
        "going": 2,
        "maybe": 1,
        "not_going": 0,
        "adults": 0,
        "kids": 1,
        "under5": 0,
        "for_others": 1,
    }
    assert "Fictional" not in str(event.metadata) and "Alpha" not in str(event.metadata)


def test_the_reminder_reaches_the_adult_answered_for(h, django_capture_on_commit_callbacks):
    e = h["event"]
    rsvp.save_settings(e, enabled=True, remind=True, actor=h["board"])
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["jamie"].person.pk: "going"},
        actor=h["pat"],
    )
    Event.objects.filter(pk=e.pk).update(starts_at=timezone.now() + datetime.timedelta(hours=12))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert rsvp.send_reminders() == 1
    assert [m.to for m in mail.outbox if "Reminder" in m.subject] == [["jamie@example.com"]]


def test_the_households_counts_are_scoped(h):
    rsvp.save_household(
        h["event"], household=_key(h["lot_a"]), answers={h["pat"].person.pk: "going"}, adults=1,
        actor=h["pat"],
    )  # fmt: skip
    rsvp.save_household(
        h["event"], household=_key(h["lot_a"], True), answers={h["tia"].person.pk: "going"},
        kids=2, actor=h["tia"],
    )  # fmt: skip
    rows = EventRsvpHousehold.objects
    assert [r.tenant for r in rows.for_user(h["pat"])] == [False]
    assert [r.tenant for r in rows.for_user(h["tia"])] == [True]
    assert not rows.for_user(h["bob"]).exists()
    # Each person's own answer rows stay their own (as before).
    assert list(EventRsvp.objects.for_user(h["pat"])) == [_row(h["event"], h["pat"])]


# --- The page --------------------------------------------------------------------------------


def test_three_choices_on_one_line_per_person_and_one_button(client, h):
    client.force_login(h["pat"])
    page = html.unescape(client.get(reverse("event_detail", args=[h["event"].pk])).content.decode())
    form = page.split('data-testid="rsvp-form"')[1].split("</form>")[0]
    assert form.count('data-testid="rsvp-person"') == 3  # Pat, Jamie, Sam
    assert form.count('class="seg"') == 3 and form.count('class="seg-opt"') == 9
    assert form.count('type="submit"') == 0 or form.count("Save our RSVP") == 1
    for label in ("Adults and teens", "Kids 5\u201312", "Under 5"):
        assert label in form
    assert "13 and up" not in page  # labels only (owner 2026-12-05)
    assert 'data-step="-1"' in form and 'data-step="1"' in form
    assert "Your answer" not in page  # the old duplicate heading is gone
    assert "Cancel our RSVP" not in page  # nothing to cancel yet


def test_homeowners_see_totals_only_and_the_board_the_head_count(client, h):
    e = h["event"]
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "going", h["jamie"].person.pk: "not_going"},
        adults=1,
        kids=1,
        actor=h["pat"],
    )
    rsvp.answer(e, answer="going", actor=h["bob"])
    client.force_login(h["bob"])
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    assert "Going: 4 people" in page and "3 adults and teens, 1 kid 5\u201312, 0 under 5" in page
    assert 'data-testid="headcount"' not in page and "1 Alpha Way" not in page
    assert "Pat Fictional" not in page
    assert client.get(reverse("event_headcount_pdf", args=[e.pk])).status_code == 404
    client.force_login(h["board"])
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    table = page.split('data-testid="headcount"')[1].split("</table>")[0]
    assert "1 Alpha Way" in table and "(1 of 2 going)" in table
    response = client.get(reverse("event_headcount_pdf", args=[e.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    text = pdf_text(response.content)
    assert "RSVP HEAD COUNT" in text and "1 Alpha Way" in text and "Going: 4 people" in text
    printed = AuditEvent.objects.get(action="event.headcount_printed")
    assert printed.metadata == {"households": 2}
    # The manager sets RSVPs up but sees no names (as before): no head count.
    client.force_login(h["manager"])
    assert client.get(reverse("event_headcount_pdf", args=[e.pk])).status_code == 404


# --- What to bring ---------------------------------------------------------------------------


@pytest.fixture
def party():
    board = make_member(board=True)
    ben = make_member(lots=[LotFactory(street_address="3 Heron Lane")])
    bob = make_member(lots=[LotFactory(street_address="5 Heron Lane")])
    dina = make_member(lots=[LotFactory(street_address="9 Heron Lane")])
    gail = make_member(lots=[LotFactory(street_address="11 Heron Lane")])
    for user, name in (
        (ben, "Ben Fictional"),
        (bob, "Bob Fictional"),
        (dina, "Dina Fictional"),
        (gail, "Gail Fictional"),
    ):
        _rename(user, name)
    club = gov.create_committee(name="Social", actor=board)
    cs.update_settings(club, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(club, person=ben.person, role="chair", actor=board)
    other = gov.create_committee(name="Welcome", actor=board)
    cs.update_settings(other, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(other, person=gail.person, actor=board)
    e = social.create_event(
        club,
        title="Fall Block Party",
        starts_at=timezone.now() + datetime.timedelta(days=7),
        location="Clubhouse lawn",
        actor=ben,
    )
    tents = social.add_want(e, item="Tents", needed=4, actor=ben)
    beer = social.add_want(e, item="Beer cases", needed=10, actor=ben)
    return {
        "board": board,
        "ben": ben,
        "bob": bob,
        "dina": dina,
        "gail": gail,
        "event": e,
        "tents": tents,
        "beer": beer,
    }


def _sheet(client, user, event):
    client.force_login(user)
    page = html.unescape(client.get(reverse("event_detail", args=[event.pk])).content.decode())
    return page, page.split('data-testid="want-list"')[1].split("</table>")[0]


def test_the_sheet_is_a_table_with_a_row_per_sign_up_and_what_remains(client, party):
    social.add_bring_item(party["event"], want=party["beer"], quantity=5, actor=party["bob"])
    social.add_bring_item(party["event"], want=party["beer"], quantity=3, actor=party["dina"])
    social.add_bring_item(party["event"], want=party["tents"], quantity=4, actor=party["dina"])
    page, table = _sheet(client, party["bob"], party["event"])
    for head in ("Item", "Requested", "Quantity", "Person"):
        assert head in table
    # D-REWORK (owner 2026-12-15): each item is one tbody: its own row (what is still needed and
    # "I'll bring"), then a row per sign-up.
    beer = next(b for b in table.split('data-testid="want-row"') if "Beer cases" in b)
    # Each sign-up on its own row: the quantity in its own cell, then who.
    assert re.search(r'class="num qty">5</td>\s*<td class="who">Bob Fictional', beer)
    assert re.search(r'class="num qty">3</td>\s*<td class="who">Dina Fictional', beer)
    # Everyone who can see the event sees the names (owner 2026-12-05).
    assert "Dina Fictional" in table
    # Then what remains, with a choice up to what is left (2).
    remaining = beer.split('data-testid="want-count"')[1].split("</tr>")[0]
    assert '<strong>2</strong> <span class="small">still needed</span>' in remaining
    assert "I'll bring" in remaining
    assert re.findall(r'<option value="(\d+)"', remaining) == ["1", "2"]
    assert 'data-testid="want-covered"' in table.split("Beer cases")[0]  # Tents: covered
    assert "4 still need" not in page and "2 items" in page


def test_signing_up_for_more_adds_to_ones_own_row(client, party):
    client.force_login(party["bob"])
    url = reverse("event_want_signup", args=[party["beer"].pk])
    client.post(url, {"quantity": 2})
    client.post(url, {"quantity": 3})
    (line,) = BringItem.objects.unscoped("t").filter(event=party["event"], removed=False)
    assert line.quantity == 5 and line.person == party["bob"].person
    client.post(url, {"quantity": 6})  # 5 + 6 > 10: refused
    line.refresh_from_db()
    assert line.quantity == 5


def test_change_shows_on_ones_own_row_only(client, party):
    mine = social.add_bring_item(
        party["event"], want=party["tents"], quantity=3, actor=party["bob"]
    )
    theirs = social.add_bring_item(
        party["event"], want=party["tents"], quantity=1, actor=party["dina"]
    )
    _page, table = _sheet(client, party["bob"], party["event"])
    assert reverse("event_bring_action", args=[mine.pk, "change"]) in table
    assert reverse("event_bring_action", args=[theirs.pk, "change"]) not in table
    # D-REWORK (owner 2026-12-15, "Can we line up the What to bring items?"): the item's row
    # says what is requested; each person's row under it says how many they bring.
    assert re.search(r"Tents</span>.*?</td>\s*<td class=\"num requested\">4</td>", table, re.S)
    assert re.search(r"class=\"num qty\">3</td>\s*<td class=\"who\">Bob Fictional", table)


def test_the_committee_adds_items_on_the_event_page(client, party):
    plain = social.create_event(
        party["event"].hosted_by,
        title="Coffee morning",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        actor=party["ben"],
    )
    client.force_login(party["ben"])
    page = client.get(reverse("event_detail", args=[plain.pk])).content.decode()
    assert 'data-testid="add-signup-sheet"' in page and "Add a sign-up sheet" in page
    client.post(reverse("event_want_add", args=[plain.pk]), {"item": "Mugs", "needed": "12"})
    page = client.get(reverse("event_detail", args=[plain.pk])).content.decode()
    assert "Add item" in page and "Mugs" in page
    client.force_login(party["bob"])
    page = client.get(reverse("event_detail", args=[plain.pk])).content.decode()
    assert "Add a sign-up sheet" not in page and "Add item</summary>" not in page


def test_whos_bringing_what_prints_for_the_committee_and_the_board(client, party):
    e = party["event"]
    social.add_bring_item(e, want=party["beer"], quantity=5, actor=party["bob"])
    social.add_bring_item(e, item="Lawn games", actor=party["dina"])
    url = reverse("event_bring_pdf", args=[e.pk])
    for who in ("ben", "board"):
        client.force_login(party[who])
        page = client.get(reverse("event_detail", args=[e.pk])).content.decode()
        assert 'data-testid="bring-print"' in page
        response = client.get(url)
        assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
        text = pdf_text(response.content)
        assert "WHO'S BRINGING WHAT" in text and "Fall Block Party" in text
        assert "Clubhouse lawn" in text and "Beer cases" in text and "Bob Fictional" in text
        assert "Arrived" in text and "Still needed" in text and "Lawn games" in text
        assert "Social Committee" in text  # the committee's name heads it
    # Homeowners and another committee's members: no button, 404.
    for who in ("bob", "gail"):
        client.force_login(party[who])
        page = client.get(reverse("event_detail", args=[e.pk])).content.decode()
        assert 'data-testid="bring-print"' not in page
        assert client.get(url).status_code == 404
    printed = AuditEvent.objects.filter(action="event.bring_printed").latest("pk")
    assert printed.metadata == {"items": 2, "lines": 2}


def test_the_bring_pdf_uses_the_committees_sender_name(client, party):
    club = party["event"].hosted_by
    cs.update_settings(club, sender_name="Heron Social Club", actor=party["board"])
    client.force_login(party["ben"])
    text = pdf_text(client.get(reverse("event_bring_pdf", args=[party["event"].pk])).content)
    assert "Heron Social Club" in text


# --- Layout and the event form ---------------------------------------------------------------


def test_side_card_forms_are_one_column_and_the_sheet_rows_keep_their_text():
    css = (ROOT / "static/css/site.css").read_text()
    events = css.split("Events, 0.77.0")[1]
    assert (
        ".split > aside .form-grid, .plain-aside .form-grid "
        "{ grid-template-columns: minmax(0, 1fr); }" in events
    )
    # The sheet's item text wraps in its own cell; Change sits at the row's end.
    assert "table.bring .itemcell { min-width: 8rem; overflow-wrap: anywhere; }" in events
    assert "table.bring .acts { text-align: right; white-space: nowrap; }" in events
    # The old list row (text squeezed to one letter a line) is gone.
    page = (ROOT / "templates/comms/event_detail.html").read_text()
    assert 'class="want-row"' not in page and "want-list" in page


def test_committee_settings_help_is_short(client, party):
    client.force_login(party["board"])
    page = html.unescape(
        # 0.78.0: the settings form is on the board's committee setup page.
        client.get(reverse("committee_manage", args=[party["event"].hosted_by_id])).content.decode()
    )
    assert "Shown as the sender name; the address stays the association's." in page
    assert "Empty = the association." in page
    assert "only the name changes" not in page


def test_the_event_form_has_no_items_box_or_guests(client, party):
    client.force_login(party["ben"])
    for url in (
        reverse("social_event_new", args=[party["event"].hosted_by_id]),
        reverse("social_event_edit", args=[party["event"].pk]),
    ):
        page = html.unescape(client.get(url).content.decode())
        assert 'name="wanted"' not in page and "Items to bring" not in page, url
        assert 'name="rsvp_max_guests"' not in page, url
        assert "Spending goes to the board" not in page, url
    page = html.unescape(
        client.get(reverse("social_event_new", args=[party["event"].hosted_by_id])).content.decode()
    )
    assert "add a sign-up sheet of items to bring" in page


# --- 0.77.0 security review R-1: a sale or a new tenancy starts fresh -------------------------


def test_a_new_household_never_inherits_the_last_ones_counts_or_name(h):
    e = h["event"]
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["pat"].person.pk: "going"},
        adults=2,
        kids=1,
        actor=h["pat"],
    )
    # The home changes hands: the counts were saved before today's household began.
    with system_access("t"):
        Account.objects.filter(lot=h["lot_a"], closed_on__isnull=True).update(
            opened_on=timezone.localdate()
        )
        EventRsvpHousehold.objects.filter(event=e, lot_id=h["lot_a"].pk, tenant=False).update(
            updated_at=timezone.now() - datetime.timedelta(days=2)
        )
    (home,) = [x for x in rsvp.households_for(h["jamie"], e) if not x.tenant]
    assert home.extras is None
    assert rsvp.initial_extras(home)["kids"] == 0
    totals = rsvp.tally(e)
    assert totals["kids"] == 0 and totals["adults"] <= 1


def test_a_former_owners_answer_is_their_own_line_on_the_head_count(h):
    e = h["event"]
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["jamie"].person.pk: "going"},
        actor=h["jamie"],
    )
    ownership = (
        h["jamie"].person.ownerships.model.objects.unscoped("t").get(person=h["jamie"].person)
    )
    community.end_ownership(ownership, end_date=days_ago(1), actor=SYSTEM)
    parts = rsvp.tally(e)["households"]
    home = [p for p in parts if p["lot_id"] == h["lot_a"].pk and not p["tenant"]]
    assert all("Jamie Fictional" not in p["names"] for p in home)
    # A coming event: someone who sold can't change the answer, so it stops
    # counting altogether (#706); a past event keeps its record.
    assert all("Jamie Fictional" not in p["names"] for p in parts)


def test_a_new_household_saves_its_own_counts_over_the_last_ones(h):
    """The home's one row is used again, from zero (D-SWEEP-MAIL)."""
    e = h["event"]
    _answer = {h["pat"].person.pk: "going"}
    rsvp.save_household(
        e, household=_key(h["lot_a"]), answers=_answer, adults=2, kids=1, actor=h["pat"]
    )
    with system_access("t"):
        Account.objects.filter(lot=h["lot_a"], closed_on__isnull=True).update(
            opened_on=timezone.localdate()
        )
        EventRsvpHousehold.objects.filter(event=e, lot_id=h["lot_a"].pk, tenant=False).update(
            updated_at=timezone.now() - datetime.timedelta(days=2)
        )
    rsvp.save_household(
        e,
        household=_key(h["lot_a"]),
        answers={h["jamie"].person.pk: "going"},
        kids=3,
        actor=h["jamie"],
    )
    row = EventRsvpHousehold.objects.unscoped("t").get(event=e, tenant=False)
    assert (row.adults, row.kids, row.under5) == (0, 3, 0)


def test_a_committee_only_event_from_before_can_be_canceled(h):
    committee = gov.create_committee(name="Garden", actor=h["board"])
    cs.update_settings(committee, kind=CommitteeKind.SOCIAL, actor=h["board"])
    committee.refresh_from_db()
    gov.appoint_committee_member(committee, person=h["pat"].person, actor=h["board"])
    private = comms.create_event(
        title="Garden plan",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        committee=committee,
        actor=h["pat"],
    )
    rsvp.save_settings(private, enabled=True, actor=h["board"])
    (home,) = rsvp.households_for(h["pat"], private)
    rsvp.save_household(
        private, household=home.key, answers={h["pat"].person.pk: "going"}, actor=h["pat"]
    )
    assert private.hosted_by_id is None
    with mock.patch.object(social, "_send_from_committee") as send:
        social.cancel_event(private, actor=h["pat"])
    assert send.call_args.args[0] == committee
    assert "The Garden committee has canceled Garden plan" in send.call_args.args[3]
