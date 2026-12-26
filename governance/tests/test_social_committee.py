"""The social committee (owner 2026-12-04, 0.72.0).

Its members run their own Social events (create, change, cancel, RSVP
limits, guests, names, announcements) without board sign-off; other
committees' members, non-members and former owners cannot. Bring lists with
"added by" lines; committee bookings outside the home's monthly limit; a
budget-line view; no spending approval; the committee's sender name rules;
replies routed to the committee, not the board. Fictional data only.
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
from comms.models import Announcement, BringItem, Event, EventCategory
from community.models import ContactProfile, Ownership
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access
from governance import committee_settings as cs
from governance import services as gov
from governance.models import CommitteeConversation, CommitteeKind
from governance.services import GovernanceError

pytestmark = pytest.mark.django_db


def _later(days=7):
    return timezone.now() + datetime.timedelta(days=days)


def _rename(user, name):
    with system_access("test"):
        user.person.display_name = name
        user.person.save()


@pytest.fixture
def w():
    board = make_member(board=True)
    ben = make_member(lots=[LotFactory(street_address="3 Heron Lane")])  # committee member
    bob = make_member(lots=[LotFactory(street_address="5 Heron Lane")])  # owner, word of mouth
    carl = make_member(lots=[LotFactory(street_address="7 Heron Lane")])  # another owner
    gail = make_member(lots=[LotFactory(street_address="9 Heron Lane")])  # other committee
    _rename(ben, "Ben Fictional")
    _rename(bob, "Bob Fictional")
    _rename(carl, "Carl Fictional")
    social_c = gov.create_committee(name="Social", actor=board)
    cs.update_settings(social_c, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(social_c, person=ben.person, role="chair", actor=board)
    other = gov.create_committee(name="Garden", actor=board)
    cs.update_settings(other, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(other, person=gail.person, actor=board)
    general = gov.create_committee(name="Landscaping", actor=board)
    gov.appoint_committee_member(general, person=carl.person, actor=board)
    event = social.create_event(social_c, title="Fall picnic", starts_at=_later(), actor=ben)
    return {
        "board": board,
        "ben": ben,
        "bob": bob,
        "carl": carl,
        "gail": gail,
        "social": social_c,
        "other": other,
        "general": general,
        "event": event,
    }


# --- Events: the committee runs its own ---------------------------------------------------------


def test_members_create_change_and_cancel_their_own_social_events(w):
    e = w["event"]
    assert e.category == EventCategory.SOCIAL and e.hosted_by == w["social"]
    assert e.audience == "members"
    # Everyone who sees the calendar sees it.
    assert Event.objects.for_user(w["carl"]).filter(pk=e.pk).exists()
    social.update_event(e, title="Fall picnic and games", location="The pavilion", actor=w["ben"])
    e.refresh_from_db()
    assert e.title == "Fall picnic and games" and e.location == "The pavilion"
    social.cancel_event(e, actor=w["ben"])
    e.refresh_from_db()
    assert e.cancelled
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"event.created", "event.changed", "event.cancelled"} <= actions
    changed = AuditEvent.objects.get(action="event.changed")
    assert changed.metadata["fields"] == "location title"
    assert "pavilion" not in str(changed.metadata).lower()


@pytest.mark.parametrize("who", ["carl", "gail", "bob"])
def test_non_members_and_other_committees_cannot_run_the_events(w, who):
    with pytest.raises(PermissionDenied):
        social.create_event(w["social"], title="x", starts_at=_later(), actor=w[who])
    with pytest.raises(PermissionDenied):
        social.update_event(w["event"], title="Taken over", actor=w[who])
    with pytest.raises(PermissionDenied):
        social.cancel_event(w["event"], actor=w[who])
    with pytest.raises(PermissionDenied):
        rsvp.save_settings(w["event"], enabled=True, cap=10, actor=w[who])


def test_a_general_committee_does_not_run_social_events(w):
    assert not social.runs(w["carl"], w["general"])
    with pytest.raises(PermissionDenied):
        social.create_event(w["general"], title="x", starts_at=_later(), actor=w["carl"])


def test_a_former_owner_on_the_committee_can_no_longer_run_its_events(w):
    from community import services as community
    from community.models import Ownership

    with system_access("test"):
        ownership = Ownership.objects.get(person=w["ben"].person)
    community.end_ownership(ownership, actor=SYSTEM)
    assert not social.runs(w["ben"], w["social"])
    with pytest.raises(PermissionDenied):
        social.update_event(w["event"], title="Still mine?", actor=w["ben"])


def test_members_set_limits_guests_and_see_who_answered(w):
    e = rsvp.save_settings(w["event"], enabled=True, cap=2, max_guests=1, actor=w["ben"])
    assert e.rsvp_cap == 2 and e.rsvp_max_guests == 1
    rsvp.answer(e, answer="going", guests=1, actor=w["carl"])
    with pytest.raises(rsvp.RsvpError):
        rsvp.answer(e, answer="going", actor=w["bob"])  # full
    names = [r.person.display_name for r in rsvp.answers_with_names(e, w["ben"])]
    assert names == ["Carl Fictional"]
    with pytest.raises(PermissionDenied):
        rsvp.answers_with_names(e, w["gail"])  # another committee's member
    with pytest.raises(PermissionDenied):
        rsvp.answers_with_names(e, w["bob"])
    slot = rsvp.add_slot(e, title="Set up tables", capacity=2, actor=w["ben"])
    rsvp.remove_slot(slot, actor=w["ben"])


def test_event_pages_for_members_and_others(client, w):
    e = w["event"]
    client.force_login(w["ben"])
    page = client.get(reverse("event_detail", args=[e.pk])).content.decode()
    assert 'data-testid="social-actions"' in page and "Spending goes to the board" not in page
    assert client.get(reverse("social_event_edit", args=[e.pk])).status_code == 200
    response = client.post(
        reverse("event_rsvp_settings", args=[e.pk]), {"enabled": "on", "cap": "30"}
    )
    assert response.status_code == 302
    client.force_login(w["carl"])
    page = client.get(reverse("event_detail", args=[e.pk])).content.decode()
    assert 'data-testid="social-actions"' not in page and 'data-testid="bring-list"' in page
    assert client.get(reverse("social_event_edit", args=[e.pk])).status_code == 404
    assert client.post(reverse("social_event_cancel", args=[e.pk])).status_code == 404
    assert client.get(reverse("social_event_new", args=[w["social"].pk])).status_code == 404
    response = client.post(reverse("event_rsvp_settings", args=[e.pk]), {"enabled": "on"})
    assert response.status_code == 403
    client.force_login(w["gail"])
    assert client.get(reverse("social_event_new", args=[w["social"].pk])).status_code == 404
    assert client.get(reverse("social_event_new", args=[w["other"].pk])).status_code == 200


def test_new_event_form_through_the_page(client, w):
    client.force_login(w["ben"])
    when = timezone.localtime(_later(10)).strftime("%Y-%m-%dT%H:%M")
    response = client.post(
        reverse("social_event_new", args=[w["social"].pk]),
        {"title": "Chili cook-off", "starts_at": when, "location": "Clubhouse"},
    )
    assert response.status_code == 302
    event = Event.objects.get(title="Chili cook-off")
    assert event.hosted_by == w["social"] and event.category == "social"
    too_long = client.post(
        reverse("social_event_new", args=[w["social"].pk]),
        {"title": "x" * (social.TITLE_MAX + 1), "starts_at": when},
    )
    assert too_long.status_code == 400
    assert not Event.objects.filter(title__startswith="xxxx").exists()


# --- Announcements: no board sign-off ------------------------------------------------------------


def test_members_announce_their_events_without_the_board(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=False):
        a = social.publish_announcement(
            w["event"], title="Picnic Saturday", body="Bring a chair.", actor=w["ben"]
        )
    assert a.from_committee == w["social"] and a.event == w["event"] and a.audience == "members"
    assert Announcement.objects.for_user(w["carl"]).filter(pk=a.pk).exists()
    for who in ("carl", "gail"):
        with pytest.raises(PermissionDenied):
            social.publish_announcement(w["event"], title="x", body="y", actor=w[who])
    with pytest.raises(social.SocialError):
        social.publish_announcement(
            w["event"], title="ok", body="z" * (social.ANNOUNCEMENT_BODY_MAX + 1), actor=w["ben"]
        )


def test_committee_email_uses_its_sender_name_and_the_same_address(w, settings):
    cs.update_settings(w["social"], sender_name="Oak Creek Social Committee", actor=w["board"])
    w["social"].refresh_from_db()
    a = social.publish_announcement(w["event"], title="Picnic", body="Come.", actor=w["ben"])
    mail.outbox = []
    sent = social.email_announcement(a)
    assert sent >= 3
    from email.utils import parseaddr

    from core.email import default_from

    _name, association_address = parseaddr(default_from())
    for message in mail.outbox:
        name, address = parseaddr(message.from_email)
        assert name == "Oak Creek Social Committee"
        assert address == association_address  # SPF, DKIM and DMARC unchanged
    assert all("Come." not in m.body for m in mail.outbox)


def test_an_owner_without_a_login_gets_the_committees_whole_message(w):
    lot = LotFactory(street_address="11 Heron Lane")
    with system_access("t"):
        people = [PersonFactory(email=f"{n}@example.com", user=None) for n in ("dana", "paper")]
        for person in people:
            Ownership.objects.create(lot=lot, person=person, start_date=days_ago(30))
        ContactProfile.objects.create(person=people[0], electronic_notice_consent=True)
    a = social.publish_announcement(w["event"], title="Picnic", body="Come at 3.", actor=w["ben"])
    mail.outbox = []
    sent = social.email_announcement(a)
    assert sent == len(mail.outbox)
    (whole,) = [m for m in mail.outbox if m.to == ["dana@example.com"]]
    assert "Come at 3." in whole.body and "sign in" not in whole.body
    assert not [m for m in mail.outbox if m.to == ["paper@example.com"]]  # chose no email
    (linked,) = [m for m in mail.outbox if m.to == [w["bob"].email]]
    assert "Come at 3." not in linked.body and "sign in first" in linked.body


# --- Bring list -------------------------------------------------------------------------------


def test_owners_sign_themselves_up(w):
    line = social.add_bring_item(w["event"], item="Folding chairs", note="6", actor=w["carl"])
    assert line.person == w["carl"].person and line.added_by == w["carl"]
    (row,) = social.bring_list(w["event"], w["bob"])
    assert row.who == "Carl Fictional" and row.added_by == "" and not row.can_change


def test_a_member_adds_a_line_for_someone_and_it_shows_added_by(client, w):
    line = social.add_bring_item(w["event"], item="Beer", person=w["bob"].person, actor=w["ben"])
    assert line.person == w["bob"].person and line.added_by == w["ben"]
    (row,) = social.bring_list(w["event"], w["carl"])
    assert row.who == "Bob Fictional" and row.added_by == "Ben Fictional"
    # Another owner sees the item, not the home or who added it (owner 2026-12-08);
    # the committee sees both.
    client.force_login(w["carl"])
    page = html.unescape(client.get(reverse("event_detail", args=[w["event"].pk])).content.decode())
    assert "Beer" in page and "Bob Fictional" not in page and "Added by Ben" not in page
    client.force_login(w["ben"])
    page = html.unescape(client.get(reverse("event_detail", args=[w["event"].pk])).content.decode())
    assert "Beer" in page and "5 Heron Lane" in page and "Added by Ben Fictional" in page
    event = AuditEvent.objects.get(action="event.bring_added")
    assert event.metadata == {"line_id": line.pk, "for_someone_else": True}
    assert "Beer" not in str(event.metadata) and "Bob" not in str(event.metadata)


def test_on_the_wanted_items_list_only_the_committee_and_board_see_who_added_or_changed(client, w):
    """0.88.0 security review P-M1: the requested items' table showed "Added
    by" and "Changed by" (a committee member's name beside another owner's
    line) to every owner. Only those who see the homes (the committee and the
    board) see them; the Person column is unchanged."""
    want = social.add_want(w["event"], item="Folding tables", needed=3, actor=w["ben"])
    line = social.add_bring_item(
        w["event"], item="Folding tables", want=want, person=w["bob"].person, actor=w["ben"]
    )
    social.change_bring_item(line, item="Folding tables", note="2 now", actor=w["ben"])
    url = reverse("event_detail", args=[w["event"].pk])
    client.force_login(w["carl"])
    page = html.unescape(client.get(url).content.decode())
    assert "Folding tables" in page
    assert 'data-testid="bring-added-by"' not in page and "Added by Ben" not in page
    assert 'data-testid="bring-changed-by"' not in page and "Changed by Ben" not in page
    client.force_login(w["ben"])
    page = html.unescape(client.get(url).content.decode())
    assert "Added by Ben Fictional" in page and "Changed by Ben Fictional" in page


def test_the_person_named_changes_or_removes_their_line_others_cannot(w):
    line = social.add_bring_item(w["event"], item="Beer", person=w["bob"].person, actor=w["ben"])
    social.change_bring_item(line, item="Cider", note="2 cases", actor=w["bob"])
    line.refresh_from_db()
    assert line.item == "Cider" and line.note == "2 cases"
    for who in ("carl", "gail"):
        with pytest.raises(PermissionDenied):
            social.change_bring_item(line, item="Nothing", actor=w[who])
        with pytest.raises(PermissionDenied):
            social.remove_bring_item(line, actor=w[who])
    # Committee members change any line.
    social.change_bring_item(line, item="Cider and beer", actor=w["ben"])
    assert AuditEvent.objects.filter(
        action="event.bring_changed", metadata__by_committee=True
    ).exists()
    social.remove_bring_item(line, actor=w["bob"])
    line.refresh_from_db()
    assert line.removed and social.bring_list(w["event"], w["bob"]) == []
    with pytest.raises(PermissionError):
        line.delete()


def test_nobody_else_posts_in_anothers_name(w):
    # An owner who is not on the committee running the event.
    with pytest.raises(PermissionDenied):
        social.add_bring_item(w["event"], item="Beer", person=w["bob"].person, actor=w["carl"])
    # A member of another committee, on this committee's event.
    with pytest.raises(PermissionDenied):
        social.add_bring_item(w["event"], item="Beer", person=w["bob"].person, actor=w["gail"])
    # The board as such is not the committee.
    with pytest.raises(PermissionDenied):
        social.add_bring_item(w["event"], item="Beer", person=w["bob"].person, actor=w["board"])
    assert not BringItem.objects.unscoped("t").exists()


def test_a_member_can_only_name_a_current_owner(w):
    from community.services import record_person

    stranger = record_person(display_name="Not An Owner", actor=SYSTEM)
    with pytest.raises(social.SocialError):
        social.add_bring_item(w["event"], item="Beer", person=stranger, actor=w["ben"])
    assert stranger not in social.owners_to_name(w["event"], w["ben"])
    assert social.owners_to_name(w["event"], w["carl"]) == []


def test_bring_list_lengths_and_closing(w):
    with pytest.raises(social.SocialError):
        social.add_bring_item(w["event"], item="x" * (social.BRING_ITEM_MAX + 1), actor=w["carl"])
    with pytest.raises(social.SocialError):
        social.add_bring_item(
            w["event"], item="Ice", note="n" * (social.BRING_NOTE_MAX + 1), actor=w["carl"]
        )
    with pytest.raises(social.SocialError):
        social.add_bring_item(w["event"], item="   ", actor=w["carl"])
    social.cancel_event(w["event"], actor=w["ben"])
    with pytest.raises(social.SocialError):
        social.add_bring_item(w["event"], item="Ice", actor=w["carl"])


def test_hostile_input_is_escaped(client, w):
    social.add_bring_item(
        w["event"], item="<script>alert(1)</script>", note='"><img src=x>', actor=w["carl"]
    )
    client.force_login(w["bob"])
    page = client.get(reverse("event_detail", args=[w["event"].pk])).content.decode()
    assert "<script>alert(1)</script>" not in page and "<img src=x>" not in page
    assert "&lt;script&gt;" in page


def test_a_former_owner_cannot_sign_up(w):
    from community import services as community
    from community.models import Ownership

    with system_access("test"):
        ownership = Ownership.objects.get(person=w["carl"].person)
    community.end_ownership(ownership, actor=SYSTEM)
    with pytest.raises(PermissionDenied):
        social.add_bring_item(w["event"], item="Ice", actor=w["carl"])


def test_bring_pages_refuse_other_peoples_lines(client, w):
    line = social.add_bring_item(w["event"], item="Beer", actor=w["bob"])
    client.force_login(w["carl"])
    url = reverse("event_bring_action", args=[line.pk, "remove"])
    assert client.post(url).status_code == 404
    client.force_login(w["bob"])
    assert client.post(url).status_code == 302
    line.refresh_from_db()
    assert line.removed
    # A member naming someone through the page.
    client.force_login(w["ben"])
    response = client.post(
        reverse("event_bring_add", args=[w["event"].pk]),
        {"item": "Ice", "person": str(w["bob"].person.pk)},
    )
    assert response.status_code == 302
    assert BringItem.objects.unscoped("t").filter(item="Ice", person=w["bob"].person).exists()
    # An owner cannot name anyone: the field is not there, and a forged value is ignored.
    client.force_login(w["carl"])
    client.post(
        reverse("event_bring_add", args=[w["event"].pk]),
        {"item": "Forged", "person": str(w["bob"].person.pk)},
    )
    forged = BringItem.objects.unscoped("t").get(item="Forged")
    assert forged.person == w["carl"].person


def test_a_member_cannot_add_lines_to_another_committees_event(w):
    gails_event = social.create_event(
        w["other"], title="Garden tour", starts_at=_later(), actor=w["gail"]
    )
    with pytest.raises(PermissionDenied):
        social.add_bring_item(gails_event, item="Pies", person=w["bob"].person, actor=w["ben"])
    line = social.add_bring_item(gails_event, item="Pies", actor=w["bob"])
    with pytest.raises(PermissionDenied):
        social.change_bring_item(line, item="Cake", actor=w["ben"])


# --- Common-area bookings (decision 3) ------------------------------------------------------------


def _area():
    from community import reservations
    from community.models import CommonArea

    area = CommonArea.objects.create(name="Clubhouse (demo)", kind="amenity")
    reservations.save_area_settings(
        area, bookable=True, needs_approval=False, monthly_limit_per_lot=1, actor=SYSTEM
    )
    return area


def _day_event(w, committee="social", who="ben", days=3, title="Pool party"):
    """A Social event on one local day, 9:00 to 23:00."""
    day = timezone.localdate() + datetime.timedelta(days=days)
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time(9)))
    return social.create_event(
        w[committee],
        title=title,
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=14),
        actor=w[who],
    )


def test_committee_bookings_do_not_count_against_the_members_home(w):
    from community import reservations

    area = _area()
    event = _day_event(w)
    lot_id = next(iter(policy.roles_for(w["ben"]).owned_lot_ids))
    start = event.starts_at + datetime.timedelta(hours=1)
    hour = datetime.timedelta(hours=1)
    committee_booking = reservations.request_reservation(
        area=area,
        lot_id=lot_id,
        starts_at=start,
        ends_at=start + hour,
        event=event,
        actor=w["ben"],
    )
    assert committee_booking.committee == w["social"] and committee_booking.event == event
    second = reservations.request_reservation(
        area=area,
        lot_id=lot_id,
        starts_at=start + 2 * hour,
        ends_at=start + 3 * hour,
        event=event,
        actor=w["ben"],
    )
    # The home's own booking still fits its limit of one a month.
    own = reservations.request_reservation(
        area=area,
        lot_id=lot_id,
        starts_at=start + 4 * hour,
        ends_at=start + 5 * hour,
        actor=w["ben"],
    )
    assert second.pk and own.committee is None
    with pytest.raises(reservations.ReservationError):
        reservations.request_reservation(
            area=area,
            lot_id=lot_id,
            starts_at=start + 6 * hour,
            ends_at=start + 7 * hour,
            actor=w["ben"],
        )
    labels = [r["label"] for r in reservations.schedule(w["carl"])]
    assert "Booked for the Social committee" in labels
    assert not any("3 Heron Lane" in label for label in labels)


def test_only_members_book_for_their_committee(w):
    from community import reservations

    area = _area()
    event = _day_event(w)
    lot_id = next(iter(policy.roles_for(w["carl"]).owned_lot_ids))
    start = event.starts_at + datetime.timedelta(hours=1)
    with pytest.raises(reservations.ReservationError, match="member"):
        reservations.request_reservation(
            area=area,
            lot_id=lot_id,
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
            event=event,
            actor=w["carl"],
        )
    assert social.bookable_events(w["carl"]) == []


# --- Spending goes to the board (decisions 3 and 4) ------------------------------------------


MONEY_WORDS = (
    "approve",
    "invoice",
    "disbursement",
    "contract",
    "budget",
    "payment",
    "payout",
    "vendor",
    "check",
    "refund",
    "writeoff",
    "capital_project",
    "insurance",
    "spend",
    "loan",
    "investment",
    "assessment",
    "ledger",
)
# What a committee member may do that touches money: claim back what they
# paid (the board approves it) and see their committee's spending.
COMMITTEE_MONEY_ALLOWED = {"reimbursement.submit", "reimbursement.menu", "committee.spending_view"}


def test_a_committee_has_no_spending_approval():
    for action, groups in policy.PERMISSIONS.items():
        if action in COMMITTEE_MONEY_ALLOWED:
            continue
        if any(word in action for word in MONEY_WORDS):
            assert policy.COMMITTEE_MEMBER not in groups, action


def test_a_committee_member_holds_no_money_power(w):
    for action in (
        "invoice.approve",
        "invoice.enter",
        "contract.manage",
        "disbursement.approve",
        "disbursement.propose",
        "reimbursement.approve",
        "budget.manage",
        "vendor.manage",
        "calendar.manage",
        "announcement.publish",
    ):
        assert not policy.can(w["ben"], action), action


def test_the_spending_banner_is_gone_and_the_rule_stays(client, w):
    """Owner 2026-12-05 (0.77.0): "Just remove it." The banner is gone from
    the four pages; the rule itself is unchanged (the tests above and below:
    no committee permission approves or moves money)."""
    client.force_login(w["ben"])
    for url in (
        reverse("committee_detail", args=[w["social"].pk]),
        reverse("social_event_new", args=[w["social"].pk]),
        reverse("committee_spending", args=[w["social"].pk]),
        reverse("event_detail", args=[w["event"].pk]),
        reverse("social_event_edit", args=[w["event"].pk]),
    ):
        page = client.get(url).content.decode()
        assert "Spending goes to the board" not in page, url
        assert 'data-testid="committee-spending-note"' not in page, url
    assert not policy.can(w["ben"], "invoice.approve")


def test_spending_view_shows_the_budget_line_totals_only(client, w):
    from operations.models import ExpenseCategory, Invoice, Vendor

    cat = ExpenseCategory.objects.create(code="6100", name="Social events (demo)")
    cs.update_settings(w["social"], budget_category=cat, set_budget_category=True, actor=w["board"])
    w["social"].refresh_from_db()
    vendor = Vendor.objects.create(name="Party Rentals (demo)")
    today = timezone.localdate()
    for n, (state, cents) in enumerate(
        [("approved", 12000), ("paid", 3000), ("pending_approval", 5000), ("draft", 999)]
    ):
        Invoice.objects.create(
            vendor=vendor,
            number=f"S{n}",
            invoice_date=today,
            amount_cents=cents,
            category=cat,
            state=state,
            entered_by=w["board"],
        )
    s = cs.spending(w["social"], actor=w["ben"])
    assert s["spent_cents"] == 15000 and s["spent_count"] == 2
    assert s["waiting_cents"] == 5000 and s["waiting_count"] == 1
    client.force_login(w["ben"])
    page = client.get(reverse("committee_spending", args=[w["social"].pk])).content.decode()
    assert "Party Rentals" not in page  # totals only
    for who in ("carl", "gail"):
        client.force_login(w[who])
        assert client.get(reverse("committee_spending", args=[w["social"].pk])).status_code == 404
    with pytest.raises(PermissionDenied):
        cs.spending(w["social"], actor=w["gail"])


# --- Sender name (decision 5) ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Oak Creek Social Committee",
        "Heron Lane Socials",
        "Friends & Neighbors (Social)",
        "",
    ],
)
def test_allowed_sender_names(name):
    assert cs.check_sender_name(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "Oak Creek Board",
        "board social",
        "BOARD",
        "The B0ard Social",
        "\u0422he \u0412oard",  # Cyrillic look-alikes
        "Bo\u0430rd Club",  # Cyrillic a
        "B\u00f6ard",
        "\uff22\uff4f\uff41\uff52\uff44",  # full-width
        "Social Manager",
        "MANAGER",
        "Man4ger desk",
        "Rnanager",
        "Clubhouse Manag\u0435r",  # Cyrillic e
    ],
)
def test_sender_names_with_board_or_manager_are_refused(name):
    with pytest.raises(GovernanceError, match="may not contain"):
        cs.check_sender_name(name)


def test_sender_name_must_differ_from_the_associations(settings):
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    for name in (settings.SITE_NAME, profile.legal_name, profile.legal_name.upper()):
        with pytest.raises(GovernanceError, match="differ"):
            cs.check_sender_name(name)


@pytest.mark.parametrize(
    "name",
    ["x" * 61, "ab", "Social <script>", 'Social "Crew"', "Social@Crew", "Social_Crew", "!!!"],
)
def test_sender_name_shape(name):
    with pytest.raises(GovernanceError):
        cs.check_sender_name(name)


def test_only_the_board_sets_it_and_it_is_audited(w):
    for who in ("ben", "carl"):
        with pytest.raises(PermissionDenied):
            cs.update_settings(w["social"], sender_name="Heron Socials", actor=w[who])
    cs.update_settings(w["social"], sender_name="Heron Socials", actor=w["board"])
    w["social"].refresh_from_db()
    assert w["social"].sender_name == "Heron Socials"
    event = AuditEvent.objects.filter(action="committee.settings_changed").latest("id")
    assert event.metadata["fields"] == "sender_name"
    assert "Heron" not in str(event.metadata)
    with pytest.raises(GovernanceError):
        cs.update_settings(w["social"], sender_name="Board Socials", actor=w["board"])


def test_the_committee_proposes_and_the_board_decides(client, w):
    proposal = cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["ben"])
    with pytest.raises(GovernanceError):
        cs.propose_sender_name(w["social"], name="Another", actor=w["ben"])  # one waiting
    for who in ("carl", "gail"):
        with pytest.raises(PermissionDenied):
            cs.propose_sender_name(w["social"], name="Hijack Socials", actor=w[who])
    with pytest.raises(GovernanceError):
        cs.propose_sender_name(w["other"], name="Board Garden", actor=w["gail"])
    with pytest.raises(PermissionDenied):
        cs.decide_sender_proposal(proposal, accept=True, actor=w["ben"])
    cs.decide_sender_proposal(proposal, accept=True, actor=w["board"])
    w["social"].refresh_from_db()
    assert w["social"].sender_name == "Heron Socials"
    actions = list(
        AuditEvent.objects.filter(action__startswith="committee.sender_name").values_list(
            "action", flat=True
        )
    )
    assert "committee.sender_name_proposed" in actions
    assert "committee.sender_name_decided" in actions


def test_a_board_member_never_decides_their_own_proposal(w):
    other_board = make_member(board=True, lots=[LotFactory(street_address="11 Heron Lane")])
    gov.appoint_committee_member(w["social"], person=other_board.person, actor=w["board"])
    proposal = cs.propose_sender_name(w["social"], name="Heron Socials", actor=other_board)
    with pytest.raises(GovernanceError, match="Another board member"):
        cs.decide_sender_proposal(proposal, accept=True, actor=other_board)


def test_settings_page_for_the_board(client, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("committee_settings_save", args=[w["social"].pk]),
        {"kind": "social", "sender_name": "Board Social"},
    )
    assert response.status_code == 302
    w["social"].refresh_from_db()
    assert w["social"].sender_name == ""  # refused
    client.force_login(w["ben"])
    response = client.post(
        reverse("committee_settings_save", args=[w["social"].pk]),
        {"kind": "general", "sender_name": "Mine"},
    )
    assert response.status_code == 403
    w["social"].refresh_from_db()
    assert w["social"].kind == "social"


# --- Replies go to the committee, not the board ----------------------------------------------


def test_the_person_and_the_committee_share_a_conversation(client, w):
    from comms import threads

    client.force_login(w["carl"])
    response = client.post(reverse("committee_conversation_start", args=[w["social"].pk]))
    assert response.status_code == 302
    conversation = CommitteeConversation.objects.unscoped("t").get(person=w["carl"].person)
    threads.post("committee_mail", conversation, body="Can I bring my dog?", actor=w["carl"])
    client.force_login(w["ben"])
    inbox_page = client.get(reverse("committee_inbox", args=[w["social"].pk])).content.decode()
    assert "Carl Fictional" in inbox_page
    obj = threads.subject_for("committee_mail", conversation.pk, w["ben"])
    threads.post("committee_mail", obj, body="Yes, on a leash.", actor=w["ben"])
    client.force_login(w["carl"])
    page = client.get(reverse("committee_conversation", args=[conversation.pk])).content.decode()
    assert "Yes, on a leash." in page and "Social committee" in page
    assert "Ben Fictional" not in page  # the committee's voice, not the member's name
    # Out of scope: another owner, another committee's member.
    for who in ("bob", "gail"):
        client.force_login(w[who])
        url = reverse("committee_conversation", args=[conversation.pk])
        assert client.get(url).status_code == 404
    # The manager reads, never answers.
    from community.models import Role

    manager = make_member(roles=[Role.MANAGER])
    acc = threads.access("committee_mail", conversation, manager)
    assert acc.read and not acc.post and not acc.post_internal
    with pytest.raises(threads.ThreadError):
        threads.post("committee_mail", conversation, body="x", internal=True, actor=w["ben"])


@pytest.fixture
def inbox_setup(settings, monkeypatch):
    from comms import inbox
    from core import credential_checks, features

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.INBOX_IMAP_HOST = "imap.mailhost.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = "board@oakcreek.example"
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = "board@oakcreek.example"
    settings.INBOX_AUTHSERV_ID = "mx.mailhost.example"
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    features.set_feature(inbox.FEATURE, True, actor=SYSTEM)


def test_a_reply_to_a_committee_email_lands_on_the_committees_thread(w, inbox_setup):
    from comms.models import InboxState, ThreadMessage
    from comms.tests.test_inbox_receiving import raw_email, receive

    address = "carl.fictional@mail.example"
    with system_access("test"):
        w["carl"].email = address
        w["carl"].save()
        w["carl"].person.email = address
        w["carl"].person.save()
    a = social.publish_announcement(w["event"], title="Picnic", body="Come.", actor=w["ben"])
    mail.outbox = []
    social.email_announcement(a)
    (to_carl,) = [m for m in mail.outbox if address in m.to]
    (reply_to,) = to_carl.reply_to
    assert reply_to.startswith("board+") and reply_to.endswith("@oakcreek.example")
    email = receive(
        raw_email(
            to=reply_to,
            sender=address,
            body="Count me in, with my neighbor.",
            message_id="<reply-1@mail.example>",
        )
    )
    conversation = CommitteeConversation.objects.unscoped("t").get(
        committee=w["social"], person=w["carl"].person
    )
    assert email.subject_kind == "committee_mail" and email.subject_id == conversation.pk
    assert email.state == InboxState.ON_THREAD and not email.hold
    with system_access("test"):
        landed = ThreadMessage.objects.get(inbound_email=email)
    assert landed.subject_kind == "committee_mail" and landed.author == w["carl"]
    # Never on a board thread.
    assert not ThreadMessage.objects.filter(
        inbound_email=email, subject_kind__in=["request", "arc", "violation", "work_order"]
    ).exists()


# --- Setup wizard, owner help, phone layout --------------------------------------------------


def test_the_setup_wizard_shows_each_committees_settings(client, w):
    from community import setup

    step = setup.BY_KEY["committees"]
    assert step.skip and step.section == "running" and not step.needed
    cs.update_settings(w["social"], sender_name="Heron Socials", actor=w["board"])
    client.force_login(w["board"])
    page = html.unescape(client.get(reverse("setup_step", args=["committees"])).content.decode())
    assert 'data-testid="setup-committees"' in page
    assert "Heron Socials" in page and "Social (runs its own community events)" in page
    assert "may not contain Board or Manager" in page


def test_owner_help_explains_events_and_the_bring_list(client, w):
    client.force_login(w["carl"])
    page = html.unescape(
        client.get(reverse("help_topic", args=["community-events"])).content.decode()
    )
    assert "The bring list" in page and "added by" in page
    assert "cannot approve spending" in page


def test_phone_layout_for_event_and_bring_list_pages():
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    block = css.split("0.72.0 (owner 2026-12-04)", 1)[1]
    assert ".bring-list" in block and ".social-actions" in block
    assert "@media (max-width: 640px)" in block and "min-height: 44px" in block


# --- Security review of 0.72.0 (CI-014) ------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Oak Creek \u2c82oard",  # Coptic capital vida for B
        "\u0299\u1d0f\u1d00\u0280\u1d05 Club",  # Latin small capitals
        "Social \u13f4oard",  # Cherokee letter that reads as B
        "\u0181oard Club",  # B with hook
        "Social \u1d0dANAGER",  # small capital M
    ],
)
def test_look_alike_letters_outside_the_folding_table_are_refused(name):
    """Review: letters from other scripts that read as Latin ones got past
    the forbidden-word check; only Latin letters (accents allowed) pass."""
    with pytest.raises(GovernanceError):
        cs.check_sender_name(name)


def test_accented_latin_sender_names_still_pass():
    assert cs.check_sender_name("Café Club Socials") == "Café Club Socials"


def test_a_committee_change_to_someones_own_line_is_not_shown_as_theirs(client, w):
    """Review: a committee member changing a line the person wrote showed
    the committee's words as the person's own."""
    line = social.add_bring_item(w["event"], item="Cider", actor=w["bob"])
    (row,) = social.bring_list(w["event"], w["carl"])
    assert row.added_by == "" and row.changed_by == ""
    social.change_bring_item(line, item="Nothing", actor=w["ben"])
    (row,) = social.bring_list(w["event"], w["carl"])
    assert row.line.item == "Nothing" and row.changed_by == "Ben Fictional"
    client.force_login(w["ben"])
    page = html.unescape(client.get(reverse("event_detail", args=[w["event"].pk])).content.decode())
    assert "Changed by Ben Fictional" in page
    # The person's own later change makes it theirs again.
    social.change_bring_item(line, item="Cider", actor=w["bob"])
    (row,) = social.bring_list(w["event"], w["carl"])
    assert row.changed_by == ""
    event = AuditEvent.objects.filter(action="event.bring_changed").first()
    assert "Ben" not in str(event.metadata) and "Nothing" not in str(event.metadata)


def test_only_a_social_committee_books_outside_the_homes_limit(w):
    """Review: a member of any committee (not only a social one) could mark
    a booking as the committee's and skip the home's monthly limit."""
    from community import reservations

    area = _area()
    lot_id = next(iter(policy.roles_for(w["carl"]).owned_lot_ids))
    start = _later(5)
    assert w["general"] not in social.bookable_committees(w["carl"])
    with pytest.raises(reservations.ReservationError):
        reservations.request_reservation(
            area=area,
            lot_id=lot_id,
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
            committee=w["general"],
            actor=w["carl"],
        )
    # Not even with a Social event of another committee.
    with pytest.raises(reservations.ReservationError):
        reservations.request_reservation(
            area=area,
            lot_id=lot_id,
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
            committee=w["general"],
            event=w["event"],
            actor=w["carl"],
        )
    assert w["social"] in social.bookable_committees(w["ben"])


def test_the_conversation_page_says_who_else_reads_it(client, w):
    """Review: the person was told only they and the committee's members
    see the conversation; the board, manager and auditor read it too."""
    client.force_login(w["carl"])
    response = client.post(reverse("committee_conversation_start", args=[w["social"].pk]))
    page = html.unescape(client.get(response.url).content.decode())
    assert "Only you and the committee's members see" not in page
    assert "the board, the manager and the auditor" in page


def test_the_email_promises_replies_to_the_committee_only_when_they_get_there(w):
    """Review: without the association inbox, a reply goes to the sending
    address, not to the committee; the email must not say otherwise."""
    a = social.publish_announcement(w["event"], title="Picnic", body="Come.", actor=w["ben"])
    mail.outbox = []
    social.email_announcement(a)
    assert mail.outbox
    assert all("Replies to this email go to" not in m.body for m in mail.outbox)


def test_with_the_inbox_the_email_says_replies_go_to_the_committee(w, inbox_setup):
    a = social.publish_announcement(w["event"], title="Picnic", body="Come.", actor=w["ben"])
    mail.outbox = []
    social.email_announcement(a)
    assert any("Replies to this email go to the Social committee" in m.body for m in mail.outbox)


# --- A committee booking names one of the committee's upcoming events (owner 2026-12-04) ------


def _reservations_on():
    from core import features

    features.set_feature("reservations", True, actor=SYSTEM)


def _book(w, *, who="ben", event=None, committee=None, start=None, hours=1, area=None):
    from community import reservations

    lot_id = next(iter(policy.roles_for(w[who]).owned_lot_ids))
    start = start or (event.starts_at + datetime.timedelta(hours=1))
    return reservations.request_reservation(
        area=area or _area(),
        lot_id=lot_id,
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=hours),
        committee=committee,
        event=event,
        actor=w[who],
    )


def test_a_committee_booking_must_name_an_event(w):
    from community import reservations

    with pytest.raises(reservations.ReservationError, match="Choose the committee's event"):
        _book(w, committee=w["social"], start=_later(3))


def test_another_committees_event_is_refused(w):
    from community import reservations

    gails_event = _day_event(w, committee="other", who="gail", title="Garden walk")
    with pytest.raises(reservations.ReservationError, match="member"):
        _book(w, event=gails_event)  # Ben is not on the Garden committee
    with pytest.raises(reservations.ReservationError, match="own events"):
        _book(w, event=gails_event, committee=w["social"])
    assert gails_event not in social.bookable_events(w["ben"])


def test_a_cancelled_or_past_event_is_refused(w):
    from community import reservations

    cancelled = _day_event(w, title="Rained out")
    social.cancel_event(cancelled, actor=w["ben"])
    cancelled.refresh_from_db()
    with pytest.raises(reservations.ReservationError, match="canceled"):
        _book(w, event=cancelled)
    past = _day_event(w, title="Last week")
    week = datetime.timedelta(days=10)
    Event.objects.filter(pk=past.pk).update(
        starts_at=past.starts_at - week, ends_at=past.ends_at - week
    )
    past.refresh_from_db()
    with pytest.raises(reservations.ReservationError, match="passed"):
        _book(w, event=past, start=_later(1))
    offered = social.bookable_events(w["ben"])
    assert cancelled not in offered and past not in offered and w["event"] in offered


def test_the_booking_must_fall_on_the_events_day(w):
    from community import reservations

    event = _day_event(w, days=3)
    with pytest.raises(reservations.ReservationError, match="day of the event"):
        _book(w, event=event, start=event.starts_at + datetime.timedelta(days=1))
    with pytest.raises(reservations.ReservationError, match="day of the event"):
        _book(w, event=event, start=event.starts_at - datetime.timedelta(days=1))
    assert _book(w, event=event).event == event


def test_the_limit_is_skipped_only_with_a_valid_event(w):
    from community import reservations

    area = _area()
    event = _day_event(w)
    lot_id = next(iter(policy.roles_for(w["ben"]).owned_lot_ids))
    own_start = event.starts_at + datetime.timedelta(days=1)
    # The home's own booking uses up its one a month...
    reservations.request_reservation(
        area=area,
        lot_id=lot_id,
        starts_at=own_start,
        ends_at=own_start + datetime.timedelta(hours=1),
        actor=w["ben"],
    )
    # ...a booking with the committee but no event does not skip the limit...
    with pytest.raises(reservations.ReservationError):
        _book(w, committee=w["social"], start=own_start + datetime.timedelta(hours=2), area=area)
    # ...a booking for the committee's event does.
    assert _book(w, event=event, area=area).event == event


def test_earlier_committee_bookings_stay_as_they_are(w):
    """Bookings made before a committee booking needed an event keep their
    committee, still do not count against the home, and still show."""
    from community import reservations
    from community.models import Reservation

    area = _area()
    lot_id = next(iter(policy.roles_for(w["ben"]).owned_lot_ids))
    start = _later(4).replace(hour=10, minute=0, second=0, microsecond=0)
    with system_access("test: a booking from before the change"):
        old = Reservation.objects.create(
            area=area,
            lot_id=lot_id,
            requested_by=w["ben"],
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
            state="confirmed",
            committee=w["social"],
        )
    own = reservations.request_reservation(
        area=area,
        lot_id=lot_id,
        starts_at=start + datetime.timedelta(hours=2),
        ends_at=start + datetime.timedelta(hours=3),
        actor=w["ben"],
    )
    assert own.committee is None  # the old committee booking did not use up the limit
    old.refresh_from_db()
    assert old.committee == w["social"] and old.event is None and old.event_cancelled_at is None
    labels = [r["label"] for r in reservations.schedule(w["board"])]
    assert any("for the Social committee" in label for label in labels)


def test_the_board_sees_the_event_and_a_cancelled_event_flags_its_bookings(client, w):
    from community import reservations

    event = _day_event(w, title="Pool party")
    res = _book(w, event=event)
    _reservations_on()
    labels = [r["label"] for r in reservations.schedule(w["board"])]
    assert any("For Pool party" in label for label in labels)
    # Owners still see only the committee, never the member's home.
    carl_labels = [r["label"] for r in reservations.schedule(w["carl"])]
    assert "Booked for the Social committee" in carl_labels
    social.cancel_event(event, actor=w["ben"])
    res.refresh_from_db()
    assert res.event_cancelled_at is not None and res.state == "confirmed"  # flagged, not removed
    assert list(reservations.flagged_for_staff(w["board"])) == [res]
    assert list(reservations.flagged_for_staff(w["ben"])) == []
    flag = AuditEvent.objects.get(action="reservation.event_cancelled")
    assert flag.metadata == {"area_id": res.area_id, "event_id": event.pk}
    client.force_login(w["board"])
    page = html.unescape(client.get(reverse("reservations")).content.decode())
    assert "Event canceled: check these bookings" in page and "For Pool party" in page
    detail = client.get(reverse("reservation_detail", args=[res.pk])).content.decode()
    assert "Keep the booking" in detail
    from core.my_items import items_for

    assert any("Event canceled" in i.title for i in items_for(w["board"]))
    # The board keeps it: the flag clears, audited.
    response = client.post(reverse("reservation_action", args=[res.pk, "keep"]))
    assert response.status_code == 302
    res.refresh_from_db()
    assert res.event_cancelled_at is None and res.state == "confirmed"
    assert AuditEvent.objects.filter(action="reservation.kept").exists()


def test_only_the_board_keeps_a_flagged_booking_and_never_its_own(client, w):
    from community import reservations

    event = _day_event(w)
    res = _book(w, event=event)
    social.cancel_event(event, actor=w["ben"])
    for who in ("ben", "carl"):
        with pytest.raises(PermissionDenied):
            reservations.keep_after_event_cancelled(res, actor=w[who])
    # Another owner cannot reach the booking at all.
    _reservations_on()
    client.force_login(w["carl"])
    assert client.post(reverse("reservation_action", args=[res.pk, "keep"])).status_code == 404
    # A board member keeping a booking for their own home is refused (D65).
    with system_access("test"):
        res.requested_by = w["board"]
        res.save(update_fields=["requested_by"])
    with pytest.raises(reservations.ReservationError):
        reservations.keep_after_event_cancelled(res, actor=w["board"])


def test_the_booking_form_offers_only_the_members_upcoming_events(client, w):
    _reservations_on()
    _area()
    gails_event = _day_event(w, committee="other", who="gail", title="Garden walk")
    cancelled = _day_event(w, title="Rained out")
    social.cancel_event(cancelled, actor=w["ben"])
    client.force_login(w["ben"])
    page = html.unescape(client.get(reverse("reservations")).content.decode())
    assert "Fall picnic" in page and "Rained out" not in page and "Garden walk" not in page
    # A posted event the member was not offered is out of scope.
    lot_id = next(iter(policy.roles_for(w["ben"]).owned_lot_ids))
    start = timezone.localtime(gails_event.starts_at + datetime.timedelta(hours=1))
    from community.models import CommonArea

    area = CommonArea.objects.get(name="Clubhouse (demo)")
    response = client.post(
        reverse("reservations"),
        {
            "area": area.pk,
            "lot": lot_id,
            "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
            "ends_at": (start + datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "event": gails_event.pk,
        },
    )
    # Refused with the form again (#719): nothing of that event on it.
    assert response.status_code == 200 and response.context["form"].errors["event"]
    assert "Garden walk" not in html.unescape(response.content.decode())
    from community.models import Reservation

    assert not Reservation.objects.unscoped("t").filter(event=gails_event).exists()
    # Carl (no social committee) gets no committee choice at all.
    client.force_login(w["carl"])
    page = client.get(reverse("reservations")).content.decode()
    assert "For a committee event" not in page


# --- "I'll bring something else" combines same names (owner 2026-12-08) -----------------------


def _page(client, w, who):
    client.force_login(w[who])
    return html.unescape(client.get(reverse("event_detail", args=[w["event"].pk])).content.decode())


def test_same_name_combines_and_shows_how_many_homes(w):
    social.add_bring_item(w["event"], item="Folding chairs", quantity=2, actor=w["bob"])
    social.add_bring_item(w["event"], item="  folding   CHAIRS ", actor=w["carl"])
    social.add_bring_item(w["event"], item="Ice", actor=w["carl"])
    groups = social.group_others(social.bring_list(w["event"], w["bob"]), w["bob"], w["event"])
    chairs, ice = groups
    assert chairs.item == "Folding chairs" and chairs.homes == 2 and chairs.quantity == 3
    assert ice.homes == 1 and not ice.many_homes


def test_two_people_in_one_home_count_as_one_home(w):
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("test"):
        lot = Ownership.objects.filter(person=w["bob"].person).first().lot
    partner = make_member(lots=[lot])
    social.add_bring_item(w["event"], item="Ice", actor=w["bob"])
    social.add_bring_item(w["event"], item="ice", actor=partner)
    (g,) = social.group_others(social.bring_list(w["event"], w["ben"]), w["ben"], w["event"])
    assert g.homes == 1 and g.quantity == 2


def test_other_owners_never_see_which_home_but_the_committee_and_board_do(client, w):
    social.add_bring_item(w["event"], item="Folding chairs", actor=w["bob"])
    social.add_bring_item(w["event"], item="Folding chairs", actor=w["carl"])
    for who in ("carl", "gail"):
        page = _page(client, w, who)
        assert "Folding chairs" in page and "2 homes bringing" in page
        assert "5 Heron Lane" not in page and "Bob Fictional" not in page
        assert 'data-testid="bring-home-list"' not in page
    for who in ("ben", "board"):
        page = _page(client, w, who)
        assert "2 homes bringing" in page
        assert "5 Heron Lane" in page and "7 Heron Lane" in page
        assert page.count("added by the home") == 2


def test_something_else_needs_no_approval_and_is_listed_at_once(client, w):
    client.force_login(w["bob"])
    resp = client.post(
        reverse("event_bring_add", args=[w["event"].pk]), {"item": "Folding chairs", "quantity": 1}
    )
    assert resp.status_code in (302, 303)
    assert "Folding chairs" in _page(client, w, "carl")


def test_the_something_else_example_is_not_beer(client, w):
    page = _page(client, w, "bob")
    assert "Folding chairs" in page and "Beer" not in page
