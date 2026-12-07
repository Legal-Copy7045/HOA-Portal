"""Events (owner 2026-12-07).

* RSVP for the household lists everyone connected to the home: every
  current owner whatever the ownership type (a "sole owner" beside a "joint
  owner" included) and the account's authorized contacts, with or without a
  login; never people of other homes. The board sees a warning on the home's
  page when the recorded ownership types disagree with the owners.
* The Calendar list card has no "Cancel this event"; the event's own page
  keeps it for those allowed.
* The committee running an event asks a home to bring something: the person
  named is emailed and sees it in My items, the home accepts, changes or
  declines it (a decline emails the committee), audited with ids only, and
  nobody else answers for that home.

Fictional data only.
"""

from __future__ import annotations

import datetime
import html

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import rsvp, social
from comms import services as comms
from comms.models import BringAssignment, BringItem, EventRsvp
from community import services as community
from community.models import Account, OwnershipType
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import my_items
from core.policy import SYSTEM
from core.scoping import system_access
from governance import committee_settings as cs
from governance import services as gov
from governance.models import CommitteeKind

pytestmark = pytest.mark.django_db


def _rename(user, name):
    with system_access("test"):
        user.person.display_name = name
        user.person.save()


def _page(client, user, url):
    client.force_login(user)
    response = client.get(url)
    assert response.status_code == 200
    return html.unescape(response.content.decode())


# --- RSVP: everyone in the home, whatever the ownership type ---------------------------------


@pytest.fixture
def home():
    """The owner's report: they are a joint owner, the other person on
    their home is (wrongly) recorded as a sole owner and has no login."""
    lot = LotFactory(street_address="4 Cedar Court")
    other_lot = LotFactory(street_address="6 Cedar Court")
    board = make_member(board=True)
    joint = make_member(email="joint@example.com")
    _rename(joint, "Jo Fictional")
    sole = PersonFactory(display_name="Sol Fictional", email="")  # no login
    community.record_ownership(
        person=sole, lot=lot, start_date=days_ago(400), ownership_type="sole", actor=SYSTEM
    )
    community.record_ownership(
        person=joint.person,
        lot=lot,
        start_date=days_ago(30),
        ownership_type=OwnershipType.JOINT,
        actor=SYSTEM,
    )
    neighbor = make_member(lots=[other_lot])
    _rename(neighbor, "Ned Fictional")
    neighbor_spouse = PersonFactory(display_name="Nora Fictional", email="")
    community.record_ownership(
        person=neighbor_spouse, lot=other_lot, start_date=days_ago(300), actor=SYSTEM
    )
    event = comms.create_event(
        title="Holiday Lights Walk",
        starts_at=timezone.now() + datetime.timedelta(days=6),
        actor=board,
    )
    rsvp.save_settings(event, enabled=True, actor=board)
    event.refresh_from_db()
    return {
        "lot": lot,
        "other_lot": other_lot,
        "board": board,
        "joint": joint,
        "sole": sole,
        "neighbor": neighbor,
        "nora": neighbor_spouse,
        "event": event,
    }


def test_household_rsvp_lists_both_owners_whatever_their_ownership_type(client, home):
    (household,) = rsvp.households_for(home["joint"], home["event"])
    names = [m.name for m in household.answering]
    assert names == ["Jo Fictional", "Sol Fictional"]  # yourself first
    sol = next(m for m in household.answering if m.name == "Sol Fictional")
    assert sol.has_login is False and sol.may_answer is True
    # Other homes' people are never listed.
    assert "Ned Fictional" not in names and "Nora Fictional" not in names
    page = _page(client, home["joint"], reverse("event_detail", args=[home["event"].pk]))
    form = page.split('data-testid="rsvp-form"')[1].split("</form>")[0]
    assert "Sol Fictional" in form and "not in the portal · you answer for them" in form
    assert f'name="answer_{home["sole"].pk}"' in form
    assert "Ned Fictional" not in form and "Nora Fictional" not in form
    # Nobody to email: the line about emailing the other adult is not shown.
    assert "We email the other adult" not in form


@pytest.mark.parametrize("types", [("sole", "sole"), ("joint", "sole"), ("trust", "entity")])
def test_every_ownership_type_counts_as_the_household(home, types):
    lot = LotFactory()
    a = make_member()
    b = make_member()
    for user, kind in zip((a, b), types, strict=True):
        community.record_ownership(
            person=user.person, lot=lot, start_date=days_ago(10), ownership_type=kind, actor=SYSTEM
        )
    (household,) = rsvp.households_for(a, home["event"])
    assert {m.person_id for m in household.answering} == {a.person.pk, b.person.pk}


def test_one_owner_answers_for_the_owner_without_a_login(client, home):
    e = home["event"]
    client.force_login(home["joint"])
    response = client.post(
        reverse("event_rsvp", args=[e.pk]),
        {
            "household": rsvp.household_key(home["lot"].pk, False),
            "answer": "going",
            f"answer_{home['sole'].pk}": "going",
        },
    )
    assert response.status_code == 302
    row = EventRsvp.objects.unscoped("t").get(event=e, person=home["sole"])
    assert row.answer == "going" and row.changed_by == home["joint"]
    assert rsvp.counts(e)["going"] == 2


def test_nobody_answers_for_another_homes_owner_without_a_login(client, home):
    client.force_login(home["joint"])
    response = client.post(
        reverse("event_rsvp", args=[home["event"].pk]),
        {
            "household": rsvp.household_key(home["lot"].pk, False),
            f"answer_{home['nora'].pk}": "going",
        },
    )
    assert response.status_code == 404
    with pytest.raises(PermissionDenied):
        rsvp.save_household(
            home["event"],
            household=rsvp.household_key(home["other_lot"].pk, False),
            answers={home["nora"].pk: "going"},
            actor=home["joint"],
        )
    assert not EventRsvp.objects.unscoped("t").filter(person=home["nora"]).exists()


def test_an_owner_without_a_login_is_not_answered_for_on_a_committee_only_event(home):
    committee = gov.create_committee(name="Lights", actor=home["board"])
    gov.appoint_committee_member(committee, person=home["joint"].person, actor=home["board"])
    private = comms.create_event(
        title="Lights planning",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        committee=committee,
        actor=home["joint"],
    )
    rsvp.save_settings(private, enabled=True, actor=home["board"])
    (household,) = rsvp.households_for(home["joint"], private)
    assert [m.name for m in household.answering] == ["Jo Fictional"]
    assert [(m.name, m.why_not) for m in household.not_answering] == [
        ("Sol Fictional", rsvp.CANNOT_ANSWER)
    ]
    with pytest.raises(PermissionDenied):
        rsvp.save_household(
            private,
            household=household.key,
            answers={home["sole"].pk: "going"},
            actor=home["joint"],
        )


def test_an_authorized_contact_without_a_login_is_in_the_household(home):
    account = Account.objects.unscoped("t").get(lot=home["lot"], closed_on__isnull=True)
    helper = PersonFactory(display_name="Hal Fictional", email="")
    community.add_account_contact(account, person=helper, kind="authorized", actor=SYSTEM)
    viewer = PersonFactory(display_name="Vi Fictional", email="")
    community.add_account_contact(account, person=viewer, kind="view_only", actor=SYSTEM)
    (household,) = rsvp.households_for(home["joint"], home["event"])
    names = {m.name for m in household.members}
    assert "Hal Fictional" in names and "Vi Fictional" not in names


def test_the_board_is_warned_when_ownership_types_disagree(client, home):
    url = reverse("lot_detail", args=[home["lot"].pk])
    page = _page(client, home["board"], url)
    warning = page.split('data-testid="ownership-type-warning"')[1].split("</p>")[0]
    assert "Sol Fictional is recorded as Sole owner" in warning
    assert "2 current owners" in warning
    # Nothing was changed.
    with system_access("t"):
        assert home["sole"].ownerships.get().ownership_type == "sole"
    # Two "sole" owners on one home are inconsistent too.
    page = _page(client, home["board"], reverse("lot_detail", args=[home["other_lot"].pk]))
    assert "Ned Fictional, Nora Fictional are recorded as Sole owner" in page
    # A consistent home shows no warning.
    single = LotFactory()
    make_member(lots=[single])
    page = _page(client, home["board"], reverse("lot_detail", args=[single.pk]))
    assert "ownership-type-warning" not in page


# --- The Calendar card has no "Cancel this event" --------------------------------------------


def test_the_calendar_card_has_no_cancel_button_and_the_event_page_does(client, home):
    e = home["event"]
    board_calendar = _page(client, home["board"], reverse("calendar"))
    rows = board_calendar.split('data-testid="calendar-rows"')[1].split("</ul>")[0]
    assert "Holiday Lights Walk" in rows
    assert 'data-testid="cancel-event"' not in rows and "Cancel this event" not in rows
    # RSVP and Add to calendar stay on the card.
    assert "RSVP" in rows and "Add to calendar" in rows
    # The event's own page keeps it, for those allowed.
    event_page = _page(client, home["board"], reverse("event_detail", args=[e.pk]))
    assert 'data-testid="cancel-event"' in event_page
    owner_page = _page(client, home["joint"], reverse("event_detail", args=[e.pk]))
    assert 'data-testid="cancel-event"' not in owner_page
    # Cancelling from the event page returns to it.
    client.force_login(home["board"])
    response = client.post(reverse("event_cancel", args=[e.pk]))
    assert response.status_code == 302
    assert response.url == reverse("event_detail", args=[e.pk])
    e.refresh_from_db()
    assert e.cancelled
    # An owner cannot cancel.
    client.force_login(home["joint"])
    assert client.post(reverse("event_cancel", args=[e.pk])).status_code in (403, 404)


# --- Asking a home to bring something --------------------------------------------------------


@pytest.fixture
def ask():
    board = make_member(board=True)
    lot_a = LotFactory(street_address="10 Maple Row")
    lot_b = LotFactory(street_address="12 Maple Row")
    lot_c = LotFactory(street_address="14 Maple Row")
    chair = make_member(lots=[lot_c], email="chair@example.com")
    member = make_member(lots=[LotFactory(street_address="16 Maple Row")], email="mem@example.com")
    ann = make_member(lots=[lot_a], email="ann@example.com")
    al = make_member(lots=[lot_a], email="al@example.com")
    bea = make_member(lots=[lot_b], email="bea@example.com")
    outsider = make_member(lots=[LotFactory()], email="other@example.com")
    for user, name in (
        (chair, "Cy Fictional"),
        (member, "Mo Fictional"),
        (ann, "Ann Fictional"),
        (al, "Al Fictional"),
        (bea, "Bea Fictional"),
        (outsider, "Oz Fictional"),
    ):
        _rename(user, name)
    club = gov.create_committee(name="Social", actor=board)
    cs.update_settings(club, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(club, person=chair.person, role="chair", actor=board)
    gov.appoint_committee_member(club, person=member.person, actor=board)
    e = social.create_event(
        club,
        title="Winter Potluck",
        starts_at=timezone.now() + datetime.timedelta(days=8),
        location="Clubhouse",
        actor=chair,
    )
    chairs = social.add_want(e, item="Folding chairs", needed=10, actor=chair)
    return {
        "board": board,
        "lot_a": lot_a,
        "lot_b": lot_b,
        "chair": chair,
        "member": member,
        "ann": ann,
        "al": al,
        "bea": bea,
        "outsider": outsider,
        "club": club,
        "event": e,
        "chairs": chairs,
    }


def _assign(client, ask, who="chair", **data):
    client.force_login(ask[who])
    return client.post(reverse("event_bring_assign", args=[ask["event"].pk]), data)


def test_a_committee_member_asks_a_home_and_the_person_is_emailed(
    client, ask, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    home_key = f"{ask['ann'].person.pk}-{ask['lot_a'].pk}"
    with django_capture_on_commit_callbacks(execute=True):
        response = _assign(client, ask, home=home_key, want=ask["chairs"].pk, quantity=4)
    assert response.status_code == 302
    line = BringItem.objects.unscoped("t").get(event=ask["event"])
    assert line.assignment == BringAssignment.ASKED
    assert line.assigned_lot == ask["lot_a"] and line.person == ask["ann"].person
    assert line.quantity == 4 and line.want == ask["chairs"] and line.added_by == ask["chair"]
    (message,) = [m for m in mail.outbox if "Asked to bring" in m.subject]
    assert message.to == ["ann@example.com"]
    assert "Winter Potluck" in message.subject
    assert "4 x Folding chairs" in message.body and "Winter Potluck" in message.body
    assert reverse("event_detail", args=[ask["event"].pk]) + "#bring" in message.body
    # The subject carries no item or name (it travels to the phone too).
    assert "Folding" not in message.subject and "Ann" not in message.subject
    # Audit: ids and a count only.
    audit = AuditEvent.objects.get(action="event.bring_assigned")
    assert audit.metadata["line_id"] == line.pk
    assert audit.metadata["lot_id"] == ask["lot_a"].pk
    assert audit.metadata["person_id"] == ask["ann"].person.pk
    assert audit.metadata["quantity"] == 4
    flat = str(audit.metadata)
    assert "Folding" not in flat and "Ann" not in flat and "@" not in flat


def test_something_else_can_be_asked_too(ask):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["bea"].person.pk,
        lot_id=ask["lot_b"].pk,
        item="Ice",
        quantity=2,
        actor=ask["member"],
    )
    assert line.want is None and line.item == "Ice" and line.assignment == "asked"


@pytest.mark.parametrize("who", ["ann", "outsider", "board"])
def test_only_the_committee_running_the_event_may_ask(client, ask, who):
    home_key = f"{ask['bea'].person.pk}-{ask['lot_b'].pk}"
    response = _assign(client, ask, who=who, home=home_key, item="Ice", quantity=1)
    assert response.status_code == 404
    assert not BringItem.objects.unscoped("t").exists()
    with pytest.raises(PermissionDenied):
        social.assign_bring_item(
            ask["event"],
            person_id=ask["bea"].person.pk,
            lot_id=ask["lot_b"].pk,
            item="Ice",
            actor=ask[who],
        )


def test_the_person_must_own_the_home_named(ask):
    with pytest.raises(social.SocialError, match="current owners"):
        social.assign_bring_item(
            ask["event"],
            person_id=ask["bea"].person.pk,
            lot_id=ask["lot_a"].pk,  # Bea does not own lot A
            item="Ice",
            actor=ask["chair"],
        )
    with pytest.raises(social.SocialError):
        social.assign_bring_item(
            ask["event"],
            person_id=ask["bea"].person.pk,
            lot_id=ask["lot_b"].pk,
            want=ask["chairs"],
            quantity=11,  # more than is wanted
            actor=ask["chair"],
        )
    assert not BringItem.objects.unscoped("t").exists()


def test_the_household_sees_it_in_my_items_and_on_the_event_page(client, ask):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        want=ask["chairs"],
        quantity=3,
        actor=ask["chair"],
    )
    for who in ("ann", "al"):  # the person named and the other owner of the home
        (item,) = [i for i in my_items.items_for(ask[who]) if i.title.startswith("Asked to bring")]
        assert item.title == "Asked to bring: Folding chairs x3"
        assert item.side == my_items.HOME
        assert item.url == reverse("event_detail", args=[ask["event"].pk]) + "#bring"
        page = _page(client, ask[who], reverse("event_detail", args=[ask["event"].pk]))
        box = page.split('data-testid="bring-asked-of-us"')[1].split("</ul>")[0]
        assert "Folding chairs" in box
        assert reverse("event_bring_action", args=[line.pk, "accept"]) in box
        assert reverse("event_bring_action", args=[line.pk, "decline"]) in box
    # Another home: nothing in My items, no answer buttons, no "asked" status.
    assert not [i for i in my_items.items_for(ask["bea"]) if i.title.startswith("Asked")]
    page = _page(client, ask["bea"], reverse("event_detail", args=[ask["event"].pk]))
    assert "bring-asked-of-us" not in page and 'data-testid="bring-asked"' not in page
    assert reverse("event_bring_action", args=[line.pk, "accept"]) not in page
    # The line itself shows publicly like any other line (names are public, D96).
    assert "Ann Fictional" in page
    # The committee sees that it is waiting.
    page = _page(client, ask["member"], reverse("event_detail", args=[ask["event"].pk]))
    assert "Asked by the committee · waiting for an answer" in page


def test_the_other_owner_accepts_and_it_leaves_my_items(client, ask):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        item="Paper plates",
        actor=ask["chair"],
    )
    client.force_login(ask["al"])
    response = client.post(reverse("event_bring_action", args=[line.pk, "accept"]))
    assert response.status_code == 302
    line.refresh_from_db()
    assert line.assignment == BringAssignment.ACCEPTED and not line.removed
    assert not [i for i in my_items.items_for(ask["ann"]) if i.title.startswith("Asked")]
    audit = AuditEvent.objects.get(action="event.bring_assignment_accepted")
    assert audit.metadata == {
        "line_id": line.pk,
        "lot_id": ask["lot_a"].pk,
        "by_person_named": False,
    }


def test_changing_it_answers_it(client, ask):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        want=ask["chairs"],
        quantity=4,
        actor=ask["chair"],
    )
    client.force_login(ask["ann"])
    response = client.post(
        reverse("event_bring_action", args=[line.pk, "change"]),
        {"item": "Folding chairs", "quantity": "2", "note": "the white ones"},
    )
    assert response.status_code == 302
    line.refresh_from_db()
    assert line.quantity == 2 and line.note == "the white ones"
    assert line.assignment == BringAssignment.ACCEPTED


def test_a_decline_takes_it_off_and_emails_the_committee(
    client, ask, django_capture_on_commit_callbacks
):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        want=ask["chairs"],
        quantity=5,
        actor=ask["chair"],
    )
    mail.outbox.clear()
    client.force_login(ask["ann"])
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("event_bring_action", args=[line.pk, "decline"]))
    assert response.status_code == 302
    line.refresh_from_db()
    assert line.assignment == BringAssignment.DECLINED and line.removed
    assert social.wants_for(ask["event"], ask["chair"])[0].left == 10  # freed again
    declined = [m for m in mail.outbox if "Declined" in m.subject]
    message = declined[0]
    told = sorted(to for m in declined for to in m.to)
    assert told == ["chair@example.com", "mem@example.com"]
    assert "10 Maple Row declined bringing 5 x Folding chairs" in message.body
    audit = AuditEvent.objects.get(action="event.bring_assignment_declined")
    assert audit.metadata["line_id"] == line.pk and audit.metadata["by_person_named"] is True
    # Answered once: a second answer is refused (the line is gone).
    response = client.post(reverse("event_bring_action", args=[line.pk, "accept"]))
    assert response.status_code == 404


def test_removing_an_asked_line_is_a_decline(client, ask, django_capture_on_commit_callbacks):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        item="Napkins",
        actor=ask["chair"],
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        social.remove_bring_item(line, actor=ask["al"])
    line.refresh_from_db()
    assert line.removed and line.assignment == BringAssignment.DECLINED
    assert [m for m in mail.outbox if "Declined" in m.subject]


@pytest.mark.parametrize("who", ["bea", "outsider"])
def test_another_home_cannot_answer_or_change_it(client, ask, who):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        item="Cups",
        actor=ask["chair"],
    )
    client.force_login(ask[who])
    for action in ("accept", "decline", "change", "remove"):
        response = client.post(
            reverse("event_bring_action", args=[line.pk, action]), {"item": "Mine now"}
        )
        assert response.status_code == 404, action
    with pytest.raises(PermissionDenied):
        social.answer_assignment(line, accept=False, actor=ask[who])
    line.refresh_from_db()
    assert line.assignment == BringAssignment.ASKED and not line.removed and line.item == "Cups"


def test_after_a_sale_the_new_owners_do_not_inherit_the_ask(ask):
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        item="Cups",
        actor=ask["chair"],
    )
    buyer = make_member()
    community.transfer_lot(ask["lot_a"], new_owners=[buyer.person], actor=SYSTEM)
    assert not social.household_may_answer(buyer, line)
    assert not [i for i in my_items.items_for(buyer) if i.title.startswith("Asked")]


def test_a_committee_only_event_asks_only_its_members(ask):
    private = comms.create_event(
        title="Planning night",
        starts_at=timezone.now() + datetime.timedelta(days=4),
        committee=ask["club"],
        actor=ask["chair"],
    )
    with system_access("t"):
        private.hosted_by = ask["club"]
        private.save(update_fields=["hosted_by"])
    homes = [label for _key, label in social.homes_to_ask(private, ask["chair"])]
    assert homes == ["Mo Fictional · 16 Maple Row"]
    with pytest.raises(social.SocialError, match="committee's members"):
        social.assign_bring_item(
            private,
            person_id=ask["ann"].person.pk,
            lot_id=ask["lot_a"].pk,
            item="Snacks",
            actor=ask["chair"],
        )


def test_the_ask_form_is_shown_to_the_committee_only(client, ask):
    url = reverse("event_detail", args=[ask["event"].pk])
    page = _page(client, ask["chair"], url)
    form = page.split('data-testid="bring-ask-form"')[1].split("</form>")[0]
    assert "Ann Fictional · 10 Maple Row" in form and "Bea Fictional · 12 Maple Row" in form
    assert "Cy Fictional" not in form  # not oneself: "I'll bring" is for that
    for who in ("ann", "board"):
        assert "bring-ask-form" not in _page(client, ask[who], url)


def test_a_suspended_login_is_named_with_the_same_neutral_reason(client, home):
    """0.82.0 review R-4: the household is never told of a board access
    decision: a suspended login reads like anyone else not answerable."""
    other = make_member(email="sus@example.com")
    _rename(other, "Sue Fictional")
    community.record_ownership(
        person=other.person, lot=home["lot"], start_date=days_ago(10), actor=SYSTEM
    )
    other.is_active = False
    other.save(update_fields=["is_active"])
    (household,) = rsvp.households_for(home["joint"], home["event"])
    assert [(m.name, m.why_not) for m in household.not_answering] == [
        ("Sue Fictional", "can't be answered for here")
    ]
    page = _page(client, home["joint"], reverse("event_detail", args=[home["event"].pk]))
    assert "Sue Fictional (can't be answered for here)" in page
    assert "suspended" not in page.lower()


def _no_login_owner_of(lot, name="Pat Fictional"):
    person = PersonFactory(display_name=name, email="")
    community.record_ownership(person=person, lot=lot, start_date=days_ago(100), actor=SYSTEM)
    return person


def test_the_home_is_emailed_only_where_its_logins_can_see_the_event(
    ask, django_capture_on_commit_callbacks
):
    """0.82.0 review R-2: when the person named has no login, the others in
    the home are emailed only if they can see the event: never for a
    committee-only event they are not invited to."""
    pat = _no_login_owner_of(ask["lot_a"])
    gov.appoint_committee_member(ask["club"], person=pat, actor=ask["board"])
    private = comms.create_event(
        title="Planning night",
        starts_at=timezone.now() + datetime.timedelta(days=4),
        committee=ask["club"],
        actor=ask["chair"],
    )
    with system_access("t"):
        private.hosted_by = ask["club"]
        private.save(update_fields=["hosted_by"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        social.assign_bring_item(
            private, person_id=pat.pk, lot_id=ask["lot_a"].pk, item="Snacks", actor=ask["chair"]
        )
    assert not [m for m in mail.outbox if "Asked to bring" in m.subject]
    # The same ask for an event everyone sees reaches the home's logins.
    with django_capture_on_commit_callbacks(execute=True):
        social.assign_bring_item(
            ask["event"], person_id=pat.pk, lot_id=ask["lot_a"].pk, item="Cups", actor=ask["chair"]
        )
    sent = [m for m in mail.outbox if "Asked to bring" in m.subject]
    assert sorted(a for m in sent for a in m.recipients()) == ["al@example.com", "ann@example.com"]


def test_the_person_named_cannot_answer_after_selling_the_home(client, ask):
    """0.82.0 review R-3: the person named answers only while they still own
    the home (here they own another home too, so they can still sign up)."""
    community.record_ownership(
        person=ask["ann"].person, lot=ask["lot_b"], start_date=days_ago(50), actor=SYSTEM
    )
    line = social.assign_bring_item(
        ask["event"],
        person_id=ask["ann"].person.pk,
        lot_id=ask["lot_a"].pk,
        item="Cups",
        actor=ask["chair"],
    )
    assert social.household_may_answer(ask["ann"], line)
    buyer = make_member()
    community.transfer_lot(ask["lot_a"], new_owners=[buyer.person], actor=SYSTEM)
    ann = type(ask["ann"]).objects.get(pk=ask["ann"].pk)
    assert not social.household_may_answer(ann, line)
    for accept in (True, False):
        with pytest.raises(PermissionDenied):
            social.answer_assignment(line, accept=accept, actor=ann)
    assert not social.can_change_line(ann, line)
    with pytest.raises(PermissionDenied):
        social.remove_bring_item(line, actor=ann)
    client.force_login(ann)
    for action in ("accept", "decline", "change", "remove"):
        response = client.post(
            reverse("event_bring_action", args=[line.pk, action]), {"item": "Mine now"}
        )
        assert response.status_code in (403, 404), action
    line.refresh_from_db()
    assert line.assignment == BringAssignment.ASKED and not line.removed and line.item == "Cups"
