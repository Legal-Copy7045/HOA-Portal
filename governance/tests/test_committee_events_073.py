"""Committee events, the sign-up sheet and the calendar's type chips (owner 2026-12-04, 0.73.0).

One way to add a committee event; every detail editable by the committee's
members, including events made through the old bare form; a sign-up sheet of
items wanted ("Chairs x10") that owners sign up for; a colored type chip on
every calendar row and event page. Fictional data only.
"""

from __future__ import annotations

import datetime
import html
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import event_types, social
from comms import services as comms
from comms.models import BringItem, BringWant, Event
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from governance import committee_settings as cs
from governance import services as gov
from governance.models import CommitteeKind

pytestmark = pytest.mark.django_db


def _bring():
    return BringItem.objects.unscoped("test")


def _later(days=7):
    return timezone.now() + datetime.timedelta(days=days)


def _stamp(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")


def _rename(user, name):
    with system_access("test"):
        user.person.display_name = name
        user.person.save()


@pytest.fixture
def w():
    board = make_member(board=True)
    ben = make_member(lots=[LotFactory(street_address="3 Heron Lane")])  # social committee
    bob = make_member(lots=[LotFactory(street_address="5 Heron Lane")])  # owner
    carl = make_member(lots=[LotFactory(street_address="7 Heron Lane")])  # general committee
    dina = make_member(lots=[LotFactory(street_address="9 Heron Lane")])  # owner
    for user, name in ((ben, "Ben Fictional"), (bob, "Bob Fictional"), (carl, "Carl Fictional")):
        _rename(user, name)
    social_c = gov.create_committee(name="Social", actor=board)
    cs.update_settings(social_c, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(social_c, person=ben.person, role="chair", actor=board)
    general = gov.create_committee(name="Landscaping", actor=board)
    gov.appoint_committee_member(general, person=carl.person, actor=board)
    return {
        "board": board,
        "ben": ben,
        "bob": bob,
        "carl": carl,
        "dina": dina,
        "social": social_c,
        "general": general,
    }


def _form(**over):
    data = {
        "title": "Christmas Party",
        "starts_at": _stamp(_later()),
        "location": "Mailboxes",
        "description": "Bring something to share.",
        "join_url": "",
        "audience": "everyone",
    }
    data.update(over)
    return data


# --- One way to add an event; every detail editable ---


def test_a_social_committee_adds_events_with_the_full_form_only(client, w):
    client.force_login(w["ben"])
    page = client.get(reverse("committee_detail", args=[w["social"].pk])).content.decode()
    assert reverse("social_event_new", args=[w["social"].pk]) in page
    assert reverse("committee_action", args=[w["social"].pk, "event"]) not in page
    assert "committee-event-new" not in page
    # The old bare form's address now leads to the full form.
    response = client.post(
        reverse("committee_action", args=[w["social"].pk, "event"]),
        {"title": "x", "starts_at": _stamp(_later())},
    )
    assert response.status_code == 302 and response.url == reverse(
        "social_event_new", args=[w["social"].pk]
    )
    assert not Event.objects.filter(title="x").exists()


def test_the_full_form_takes_every_detail_the_sheet_and_the_rsvp(client, w):
    client.force_login(w["ben"])
    closes = _later(5)
    response = client.post(
        reverse("social_event_new", args=[w["social"].pk]),
        _form(
            ends_at=_stamp(_later() + datetime.timedelta(hours=3)),
            join_url="https://meet.example.org/party",
            rsvp_enabled="on",
            rsvp_cap="30",
            rsvp_deadline=_stamp(closes),
            # Owner 2026-12-05 (0.77.0): the sign-up sheet is its own step on
            # the event's page; the form has no items box, and one sent is ignored.
            wanted="Chairs x10\nDessert \u00d76\nIce",
        ),
    )
    assert response.status_code == 302
    e = Event.objects.get(title="Christmas Party")
    assert e.join_url == "https://meet.example.org/party" and e.ends_at
    assert e.rsvp_enabled and e.rsvp_cap == 30 and e.rsvp_max_guests == 0
    assert e.audience == "members" and e.hosted_by == w["social"]
    assert not BringWant.objects.filter(event=e).exists()


def test_a_committee_only_community_event_is_hidden_from_other_owners(client, w):
    client.force_login(w["ben"])
    client.post(reverse("social_event_new", args=[w["social"].pk]), _form(audience="committee"))
    e = Event.objects.get(title="Christmas Party")
    assert e.audience == "committee" and e.committee == w["social"] and e.hosted_by == w["social"]
    assert not Event.objects.for_user(w["bob"]).filter(pk=e.pk).exists()
    client.force_login(w["bob"])
    assert client.get(reverse("event_detail", args=[e.pk])).status_code == 404


def test_the_old_bare_event_becomes_editable_on_a_general_committee(client, w):
    client.force_login(w["carl"])
    e = comms.create_event(
        title="Christmas Party",
        starts_at=_later(),
        location="Mailboxes",
        committee=w["general"],
        actor=w["carl"],
    )
    assert e.description == "" and e.join_url == ""
    page = html.unescape(
        client.get(reverse("committee_detail", args=[w["general"].pk])).content.decode()
    )
    assert reverse("committee_event_edit", args=[e.pk]) in page
    assert "set this committee's type to Social" in page  # plain words, no commands
    edit = client.get(reverse("committee_event_edit", args=[e.pk]))
    assert edit.status_code == 200
    ends = _stamp(_later() + datetime.timedelta(hours=4))
    response = client.post(
        reverse("committee_event_edit", args=[e.pk]),
        _form(
            title="Christmas Party",
            location="Clubhouse",
            ends_at=ends,
            join_url="https://meet.example.org/xmas",
            description="Potluck. Kids welcome.",
            starts_at=_stamp(e.starts_at),
        ),
    )
    assert response.status_code == 302
    e.refresh_from_db()
    assert e.location == "Clubhouse" and e.ends_at and e.description.startswith("Potluck")
    assert e.audience == "committee"  # still the committee's own event
    changed = AuditEvent.objects.filter(action="event.changed").latest("pk")
    assert set(changed.metadata["fields"].split()) >= {"location", "description", "join_url"}
    assert "Clubhouse" not in str(changed.metadata) and "Potluck" not in str(changed.metadata)
    # The event page shows the type chip and the change link to the committee.
    body = client.get(reverse("event_detail", args=[e.pk])).content.decode()
    assert 'data-type="committee"' in body and "Committee: Landscaping" in body
    assert reverse("committee_event_edit", args=[e.pk]) in body


@pytest.mark.parametrize("who", ["ben", "bob", "dina"])
def test_non_members_cannot_add_or_edit_a_committee_event(client, w, who):
    e = comms.create_event(
        title="Spring cleanup", starts_at=_later(), committee=w["general"], actor=w["carl"]
    )
    client.force_login(w[who])
    assert client.get(reverse("committee_event_new", args=[w["general"].pk])).status_code == 404
    assert (
        client.post(reverse("committee_event_new", args=[w["general"].pk]), _form()).status_code
        == 404
    )
    assert client.get(reverse("committee_event_edit", args=[e.pk])).status_code == 404
    assert (
        client.post(reverse("committee_event_edit", args=[e.pk]), _form(title="Hijack")).status_code
        == 404
    )
    with pytest.raises(PermissionDenied):
        comms.update_committee_event(e, title="Hijack", actor=w[who])
    e.refresh_from_db()
    assert e.title == "Spring cleanup"


def test_a_started_committee_event_cannot_be_changed(w):
    e = comms.create_event(title="Old", starts_at=_later(), committee=w["general"], actor=w["carl"])
    Event.objects.filter(pk=e.pk).update(starts_at=timezone.now() - datetime.timedelta(hours=1))
    with pytest.raises(comms.CommsError):
        comms.update_committee_event(e, title="Late", actor=w["carl"])


def test_a_social_committee_changes_an_event_made_through_the_bare_form(client, w):
    legacy = comms.create_event(
        title="Christmas Party", starts_at=_later(), committee=w["social"], actor=w["ben"]
    )
    assert legacy.hosted_by is None
    client.force_login(w["ben"])
    page = client.get(reverse("committee_detail", args=[w["social"].pk])).content.decode()
    assert reverse("social_event_edit", args=[legacy.pk]) in page  # listed with Change
    # The general change page sends a social committee to the full form.
    assert client.get(reverse("committee_event_edit", args=[legacy.pk])).status_code == 302
    response = client.post(
        reverse("social_event_edit", args=[legacy.pk]),
        _form(starts_at=_stamp(legacy.starts_at), audience="everyone", rsvp_enabled="on"),
    )
    assert response.status_code == 302
    legacy.refresh_from_db()
    assert legacy.hosted_by == w["social"] and legacy.category == "social"
    assert legacy.audience == "members" and legacy.committee_id is None
    assert legacy.rsvp_enabled and legacy.description == "Bring something to share."
    # It now has the sign-up sheet, and every owner sees it.
    client.force_login(w["bob"])
    body = client.get(reverse("event_detail", args=[legacy.pk])).content.decode()
    assert 'id="bring"' in body and 'data-type="social"' in body


def test_other_committees_and_owners_cannot_change_a_legacy_social_event(client, w):
    legacy = comms.create_event(
        title="Christmas Party", starts_at=_later(), committee=w["social"], actor=w["ben"]
    )
    for who in ("carl", "bob"):
        client.force_login(w[who])
        assert client.get(reverse("social_event_edit", args=[legacy.pk])).status_code == 404
        assert (
            client.post(reverse("social_event_edit", args=[legacy.pk]), _form()).status_code == 404
        )


# --- The sign-up sheet --------------------------------------------------------------------------


@pytest.fixture
def sheet(w):
    e = social.create_event(w["social"], title="Fall picnic", starts_at=_later(), actor=w["ben"])
    chairs = social.add_want(e, item="Chairs", needed=10, actor=w["ben"])
    return {"event": e, "chairs": chairs}


def test_members_add_items_owners_cannot(client, w, sheet):
    e = sheet["event"]
    for who in ("bob", "dina", "carl"):
        client.force_login(w[who])
        assert (
            client.post(
                reverse("event_want_add", args=[e.pk]), {"item": "Cake", "needed": 2}
            ).status_code
            == 404
        )
        with pytest.raises(PermissionDenied):
            social.add_want(e, item="Cake", needed=2, actor=w[who])
    assert BringWant.objects.filter(event=e).count() == 1
    client.force_login(w["ben"])
    client.post(reverse("event_want_add", args=[e.pk]), {"item": "Cake", "needed": 2})
    assert BringWant.objects.filter(event=e, item="Cake", needed=2).exists()
    added = AuditEvent.objects.filter(action="event.want_added").latest("pk")
    assert "Cake" not in str(added.metadata)


def test_owners_sign_up_for_an_item_and_cannot_take_more_than_is_wanted(client, w, sheet):
    e, chairs = sheet["event"], sheet["chairs"]
    client.force_login(w["bob"])
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    sheet_html = page.split('data-testid="want-list"')[1].split("</table>")[0]
    assert "Chairs" in sheet_html and "Nobody yet" in sheet_html and "still needed" in sheet_html
    assert (
        client.post(reverse("event_want_signup", args=[chairs.pk]), {"quantity": 4}).status_code
        == 302
    )
    line = _bring().get(event=e, person=w["bob"].person)
    assert line.want == chairs and line.quantity == 4 and line.item == "Chairs"
    client.force_login(w["dina"])
    client.post(reverse("event_want_signup", args=[chairs.pk]), {"quantity": 7})  # 4 + 7 > 10
    assert not _bring().filter(event=e, person=w["dina"].person).exists()
    client.post(reverse("event_want_signup", args=[chairs.pk]), {"quantity": 6})
    assert _bring().get(event=e, person=w["dina"].person).quantity == 6
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    assert 'data-testid="want-covered"' in page and "Bob Fictional" in page


def test_a_member_enters_a_sign_up_for_someone_and_it_shows_entered_by(client, w, sheet):
    e, chairs = sheet["event"], sheet["chairs"]
    client.force_login(w["ben"])
    response = client.post(
        reverse("event_want_signup", args=[chairs.pk]),
        {"quantity": 3, "person": w["bob"].person.pk},
    )
    assert response.status_code == 302
    line = _bring().get(event=e, person=w["bob"].person)
    assert line.added_by == w["ben"] and line.quantity == 3
    # 0.88.0 security review P-M1: only the committee and the board see who
    # entered it; another owner does not.
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    assert "Added by Ben Fictional" in page
    client.force_login(w["dina"])
    page = html.unescape(client.get(reverse("event_detail", args=[e.pk])).content.decode())
    assert "Added by Ben Fictional" not in page
    # An owner cannot name someone else.
    assert (
        client.post(
            reverse("event_want_signup", args=[chairs.pk]),
            {"quantity": 1, "person": w["bob"].person.pk},
        ).status_code
        == 404
    )


def test_an_owner_sees_and_changes_only_their_own_sign_up(client, w, sheet):
    e, chairs = sheet["event"], sheet["chairs"]
    social.add_bring_item(e, want=chairs, quantity=2, actor=w["bob"])
    line = _bring().get(event=e, person=w["bob"].person)
    client.force_login(w["dina"])
    for action in ("change", "remove"):
        assert (
            client.post(
                reverse("event_bring_action", args=[line.pk, action]),
                {"item": "Chairs", "quantity": 9},
            ).status_code
            == 404
        )
    body = client.get(reverse("event_detail", args=[e.pk])).content.decode()
    assert reverse("event_bring_action", args=[line.pk, "change"]) not in body
    client.force_login(w["bob"])
    assert (
        client.post(
            reverse("event_bring_action", args=[line.pk, "change"]),
            {"item": "Chairs", "quantity": 5},
        ).status_code
        == 302
    )
    line.refresh_from_db()
    assert line.quantity == 5
    # Not past what is wanted.
    client.post(
        reverse("event_bring_action", args=[line.pk, "change"]), {"item": "Chairs", "quantity": 11}
    )
    line.refresh_from_db()
    assert line.quantity == 5


def test_an_owner_of_another_event_cannot_reach_the_sheet(client, w, sheet):
    other = comms.create_event(
        title="Board only", starts_at=_later(), audience="board", actor=w["board"]
    )
    assert other.pk
    committee_only = comms.create_event(
        title="Private", starts_at=_later(), committee=w["general"], actor=w["carl"]
    )
    want = BringWant.objects.create(
        event=committee_only, item="Pens", needed=1, created_by=w["carl"]
    )
    client.force_login(w["bob"])
    assert (
        client.post(reverse("event_want_signup", args=[want.pk]), {"quantity": 1}).status_code
        == 404
    )
    assert client.post(reverse("event_want_action", args=[want.pk, "remove"])).status_code == 404


def test_members_change_and_remove_items_and_sign_ups_stay(w, sheet):
    e, chairs = sheet["event"], sheet["chairs"]
    social.add_bring_item(e, want=chairs, quantity=4, actor=w["bob"])
    with pytest.raises(social.SocialError):
        social.change_want(chairs, item="Chairs", needed=3, actor=w["ben"])
    social.change_want(chairs, item="Folding chairs", needed=12, actor=w["ben"])
    line = _bring().get(event=e, person=w["bob"].person)
    assert line.item == "Folding chairs"
    with pytest.raises(PermissionDenied):
        social.change_want(chairs, item="Mine", needed=1, actor=w["bob"])
    social.remove_want(chairs, actor=w["ben"])
    line.refresh_from_db()
    assert line.want is None and not line.removed and line.quantity == 4
    assert not social.wants_for(e, w["bob"])
    fields = AuditEvent.objects.get(action="event.want_changed").metadata["fields"]
    assert set(fields.split()) == {"item", "needed"}


def test_a_closed_event_takes_no_sign_ups(w, sheet):
    e, chairs = sheet["event"], sheet["chairs"]
    Event.objects.filter(pk=e.pk).update(starts_at=timezone.now() - datetime.timedelta(hours=1))
    e.refresh_from_db()
    with pytest.raises(social.SocialError):
        social.add_bring_item(e, want=chairs, quantity=1, actor=w["bob"])


# --- The calendar's type chips ------------------------------------------------------------------


def test_the_type_of_each_kind_of_event_and_meeting(w):
    general = Event(title="Yard sale", starts_at=_later(), created_by=w["board"])
    assert event_types.for_event(general) == event_types.EventType("community", "Community")
    soc = social.create_event(w["social"], title="Picnic", starts_at=_later(), actor=w["ben"])
    assert event_types.for_event(soc).key == "social"
    own = comms.create_event(
        title="Mulch", starts_at=_later(), committee=w["general"], actor=w["carl"]
    )
    t = event_types.for_event(own)
    assert t.key == "committee" and t.label == "Committee: Landscaping"
    for kind, key, label in (
        ("board", "board", "Board meeting"),
        ("annual", "annual", "Annual meeting"),
        ("special", "special", "Special meeting"),
        ("executive", "executive", "Executive session"),
        ("committee", "committee-meeting", "Committee meeting"),
    ):
        assert event_types.for_meeting(SimpleNamespace(kind=kind)) == event_types.EventType(
            key, label
        )
        assert event_types.for_event(general, SimpleNamespace(kind=kind)).key == key
    assert event_types.for_meeting(SimpleNamespace(kind="mystery")).key == "community"


def test_every_meeting_kind_has_a_chip():
    from governance.models import MeetingKind

    for kind in MeetingKind.values:
        assert event_types.for_meeting(SimpleNamespace(kind=kind)).key != "community"


def test_the_calendar_shows_a_chip_on_every_row_beside_the_old_badges(client, w):
    social.create_event(w["social"], title="Picnic", starts_at=_later(2), actor=w["ben"])
    comms.create_event(title="Yard sale", starts_at=_later(3), audience="members", actor=w["board"])
    comms.create_event(title="Mulch", starts_at=_later(4), committee=w["general"], actor=w["carl"])
    client.force_login(w["carl"])
    page = html.unescape(client.get(reverse("calendar")).content.decode())
    rows = page.count('class="todo cal-row"')
    assert rows >= 3 and page.count('data-testid="type-chip"') == rows
    for key in ("social", "community", "committee"):
        assert f'data-type="{key}"' in page
    assert "Committee: Landscaping" in page
    client.force_login(w["bob"])  # not on the committee: never sees its event
    assert "Committee: Landscaping" not in client.get(reverse("calendar")).content.decode()


# --- Contrast of the chip colors, light and dark -----------------------------------------------


def _luminance(hex_color):
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def css_block():
    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    start = css.index("Event type chips")
    return css[start : css.index("Committee event form and sign-up sheet")]


def _chip_colors():
    block = css_block()
    out = {}
    for key, part, value in re.findall(r"--type-([a-z-]+)-(bg|ink): (#[0-9a-f]{6})", block):
        out.setdefault(key, {})[part] = value
    return out


def test_chip_colors_are_readable_and_distinct_and_stay_light_in_dark_mode():
    colors = _chip_colors()
    assert set(colors) == set(event_types.KEYS)
    for key, c in colors.items():
        assert _contrast(c["bg"], c["ink"]) >= 4.5, key
        assert _contrast(c["bg"], "#ffffff") < 1.4  # tints, so the text carries the meaning
    assert len({c["bg"] for c in colors.values()}) == len(colors)  # each type its own color
    assert "prefers-color-scheme" not in css_block()  # no dark palette: the chips stay light


# --- Review findings (owner decisions 2026-12-04) ---


def _private_event(w):
    return social.create_event(
        w["social"], title="Planning night", starts_at=_later(), committee_only=True, actor=w["ben"]
    )


def test_the_old_post_address_creates_nothing_for_any_committee(client, w):
    for key, target in (("general", "committee_event_new"), ("social", "social_event_new")):
        client.force_login(w["carl" if key == "general" else "ben"])
        response = client.post(
            reverse("committee_action", args=[w[key].pk, "event"]),
            {"title": "Bare", "starts_at": _stamp(_later())},
        )
        assert response.status_code == 302 and response.url == reverse(target, args=[w[key].pk])
    assert not Event.objects.filter(title="Bare").exists()


def test_a_committee_only_event_cannot_be_announced(client, w):
    private = _private_event(w)
    with pytest.raises(social.SocialError):
        social.publish_announcement(private, title="Join us", body="Come along", actor=w["ben"])
    client.force_login(w["ben"])
    assert (
        reverse("social_event_announce", args=[private.pk])
        not in client.get(reverse("event_detail", args=[private.pk])).content.decode()
    )
    response = client.get(reverse("social_event_announce", args=[private.pk]))
    assert response.status_code == 302 and response.url == reverse(
        "social_event_edit", args=[private.pk]
    )
    # An event everyone can see still announces, and shows the button.
    public = social.create_event(w["social"], title="Picnic", starts_at=_later(), actor=w["ben"])
    assert (
        reverse("social_event_announce", args=[public.pk])
        in client.get(reverse("event_detail", args=[public.pk])).content.decode()
    )


def test_an_unadopted_event_cannot_be_announced_through_the_service(w):
    legacy = comms.create_event(
        title="Old", starts_at=_later(), committee=w["social"], actor=w["ben"]
    )
    with pytest.raises(social.SocialError):
        social.publish_announcement(legacy, title="x", body="y", actor=w["ben"])


def test_only_people_who_can_see_a_committee_only_event_can_be_named(w):
    private = _private_event(w)
    gov.appoint_committee_member(w["social"], person=w["bob"].person, actor=w["board"])
    named = {p.pk for p in social.owners_to_name(private, w["ben"])}
    assert w["bob"].person.pk in named and w["ben"].person.pk in named
    assert w["dina"].person.pk not in named and w["carl"].person.pk not in named
    want = social.add_want(private, item="Plates", needed=4, actor=w["ben"])
    with pytest.raises(social.SocialError):
        social.add_bring_item(private, want=want, person=w["dina"].person, actor=w["ben"])
    social.add_bring_item(private, want=want, person=w["bob"].person, actor=w["ben"])
    # A community event still lets a member name any current owner.
    public = social.create_event(w["social"], title="Picnic", starts_at=_later(), actor=w["ben"])
    assert w["dina"].person.pk in {p.pk for p in social.owners_to_name(public, w["ben"])}


def test_an_edit_without_who_sees_it_keeps_a_committee_only_event_private(client, w):
    private = _private_event(w)
    client.force_login(w["ben"])
    data = _form(starts_at=_stamp(private.starts_at), title="Planning night")
    data.pop("audience")
    assert client.post(reverse("social_event_edit", args=[private.pk]), data).status_code == 302
    private.refresh_from_db()
    assert private.audience == "committee" and private.committee == w["social"]


def test_the_committee_event_service_refuses_social_and_read_only(w, monkeypatch):
    social_event = social.create_event(
        w["social"], title="Picnic", starts_at=_later(), actor=w["ben"]
    )
    with pytest.raises(PermissionDenied):
        comms.update_committee_event(social_event, title="x", actor=w["ben"])
    own = comms.create_event(
        title="Mulch", starts_at=_later(), committee=w["general"], actor=w["carl"]
    )

    def refuse(actor):
        raise PermissionDenied("read_only")

    monkeypatch.setattr("community.services._refuse_read_only", refuse)
    with pytest.raises(PermissionDenied):
        comms.update_committee_event(own, title="x", actor=w["carl"])


def test_removing_a_wanted_item_keeps_the_item_on_lines_already_removed(w, sheet):
    e, chairs = sheet["event"], sheet["chairs"]
    gone = social.add_bring_item(e, want=chairs, quantity=2, actor=w["bob"])
    social.remove_bring_item(gone, actor=w["bob"])
    live = social.add_bring_item(e, want=chairs, quantity=3, actor=w["dina"])
    social.remove_want(chairs, actor=w["ben"])
    gone.refresh_from_db()
    live.refresh_from_db()
    assert gone.want_id == chairs.pk and gone.removed
    assert live.want_id is None and not live.removed


def test_a_board_only_event_has_its_own_chip(w):
    event = Event(title="Budget talk", starts_at=_later(), audience="board", created_by=w["board"])
    assert event_types.for_event(event) == event_types.EventType("board-only", "Board")


def test_the_for_list_has_no_me_for_someone_who_cannot_sign_up_themselves():
    from comms.bring_views import BringForm

    people = [SimpleNamespace(pk=1, display_name="Bob")]
    form = BringForm(owners=people, can_self=False)
    assert ("", "Me") not in form.fields["person"].choices and form.fields["person"].required
    form = BringForm(owners=people, can_self=True)
    assert ("", "Me") in form.fields["person"].choices and not form.fields["person"].required
