"""Inbox tags (0.73.0, owner 2026-12-04): the board's categories for filed
email. Board-only create and archive (never deleted), defaults seeded once,
File (one email or several, from the list too) asks for at least one active
tag, a board member creates a tag in place without losing the ticked emails,
retagging keeps the history, Filed shows chips, counts and a filter (with
"No tag"), tag names are searchable, archived tags are not offered but still
shown on old email, input limits. Fictional data only."""

from __future__ import annotations

import itertools

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_tags, inbox_ui
from comms.models import (
    InboundEmail,
    InboundEmailPerson,
    InboxAction,
    InboxActionKind,
    InboxActionTag,
    InboxAuth,
    InboxHold,
    InboxState,
    InboxTag,
)
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db
_n = itertools.count(1)
DEFAULTS = 18


@pytest.fixture(autouse=True)
def inbox_on(monkeypatch):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    monkeypatch.setattr(inbox_ui, "_reply_address", lambda: "board@oakcreek.example")


@pytest.fixture
def w():
    lot_a, lot_b = LotFactory(), LotFactory()
    owner_a = make_member(lots=[lot_a], email="pat@owners.example")
    owner_b = make_member(lots=[lot_b], email="sam@owners.example")
    return {
        "owner_a": owner_a,
        "owner_b": owner_b,
        "person_a": _person(owner_a),
        "person_b": _person(owner_b),
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
    }


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def mail(*, sender="stranger@else.example", people=(), subject="Hi"):
    n = next(_n)
    with system_access("test"):
        email = InboundEmail.objects.create(
            dedupe=f"t{n}",
            message_id=f"<t{n}@x>",
            sender_address=sender,
            sender_hash=f"th{n}",
            to_address="board@oakcreek.example",
            subject=subject,
            text="Hello",
            received_at=timezone.now(),
            auth=InboxAuth.CHECKED,
            state=InboxState.INBOX,
            hold=InboxHold.OTHER if not people else InboxHold.NO_MATCH,
        )
        for p in people:
            InboundEmailPerson.objects.create(email=email, person=p)
    return email


def tag(name):
    return InboxTag.objects.get(name_key=name.lower())


def state_of(email):
    from comms.inbox import current_state

    return current_state(email)


# --- The list of tags ------------------------------------------------------------------------


def test_defaults_seeded_once():
    assert InboxTag.objects.count() == DEFAULTS
    names = set(InboxTag.objects.values_list("name", flat=True))
    assert {"Maintenance", "Snow removal", "Architectural (ARC)", "Other"} <= names
    from importlib import import_module

    migration = import_module("comms.migrations.0034_inbox_tags")
    from django.apps import apps

    migration.seed_tags(apps, None)  # run again: nothing doubles
    assert InboxTag.objects.count() == DEFAULTS


def test_board_creates_and_archives_never_deletes(client, w):
    client.force_login(w["board"])
    client.post(reverse("inbox_tag_create"), {"name": "  Pool   gate ", "description": "The pool"})
    t = tag("pool gate")
    assert t.name == "Pool gate" and t.created_by == w["board"]
    client.post(reverse("inbox_tag_toggle", args=[t.pk]), {"active": "0"})
    t.refresh_from_db()
    assert not t.active and t.archived_by == w["board"]
    client.post(reverse("inbox_tag_toggle", args=[t.pk]), {"active": "1"})
    t.refresh_from_db()
    assert t.active and t.archived_at is None
    with pytest.raises(PermissionError):
        t.delete()
    actions = set(
        AuditEvent.objects.filter(action__startswith="inbox.tag_").values_list("action", flat=True)
    )
    assert actions == {"inbox.tag_created", "inbox.tag_archived", "inbox.tag_unarchived"}
    meta = AuditEvent.objects.get(action="inbox.tag_created").metadata
    assert meta == {"tag_id": t.pk}


@pytest.mark.parametrize("who", ["manager", "auditor", "owner_a"])
def test_only_the_board_creates_or_archives(client, w, who):
    client.force_login(w[who])
    assert client.post(reverse("inbox_tag_create"), {"name": "Sneaky"}).status_code == 403
    t = tag("Maintenance")
    assert client.post(reverse("inbox_tag_toggle", args=[t.pk]), {"active": "0"}).status_code == 403
    assert not InboxTag.objects.filter(name_key="sneaky").exists()
    t.refresh_from_db()
    assert t.active


@pytest.mark.parametrize(
    "name",
    ["", "   ", "x" * 41, "<b>bold</b>", "bell\x07here", "evil\u202eright", "zero\u200bwidth"],
)
def test_input_limits(w, name):
    with pytest.raises(inbox_tags.TagError):
        inbox_tags.create_tag(name, w["board"])


def test_names_unique_ignoring_case_and_archived_refused(w):
    existing, created = inbox_tags.create_tag("maintenance", w["board"])
    assert not created and existing == tag("Maintenance")
    inbox_tags.set_active(tag("Legal"), active=False, actor=w["board"])
    with pytest.raises(inbox_tags.TagError, match="archived"):
        inbox_tags.create_tag("LEGAL", w["board"])
    with pytest.raises(inbox_tags.TagError):
        inbox_tags.create_tag("ok", w["board"], description="d" * 201)


def test_too_many_tags_at_once():
    with pytest.raises(inbox_tags.TagError):
        inbox_tags.chosen([t.pk for t in InboxTag.objects.all()[:11]])


# --- Filing with tags --------------------------------------------------------------------------


def test_file_one_email_needs_a_tag(client, w):
    email = mail()
    client.force_login(w["board"])
    client.post(reverse("inbox_file", args=[email.pk]))
    assert state_of(email) == InboxState.INBOX  # refused: no tag
    client.post(reverse("inbox_file", args=[email.pk]), {"tags": [tag("Parking").pk]})
    assert state_of(email) == InboxState.FILED
    assert [t.name for t in inbox_tags.current_tags([email])[email.pk]] == ["Parking"]
    assert AuditEvent.objects.get(action="inbox.filed").metadata == {
        "email_id": email.pk,
        "tag_ids": str(tag("Parking").pk),
    }


def test_archived_tag_is_not_offered_or_accepted_but_shows_on_old_mail(client, w):
    old = mail(subject="Old one")
    inbox_ui.file_email(old, w["board"], tags=[tag("Insurance")])
    inbox_tags.set_active(tag("Insurance"), active=False, actor=w["board"])
    client.force_login(w["board"])
    fresh = mail(subject="New one")
    html = client.get(reverse("inbox_email", args=[fresh.pk])).content.decode()
    picker = html[html.index('data-testid="tag-picker"') :]
    assert "Insurance" not in picker[: picker.index("</fieldset>")]
    client.post(reverse("inbox_file", args=[fresh.pk]), {"tags": [tag("Insurance").pk]})
    assert state_of(fresh) == InboxState.INBOX
    html = client.get(reverse("inbox_email", args=[old.pk])).content.decode()
    assert "Insurance (archived)" in html


def test_manager_files_with_tags_but_cannot_create_one(client, w):
    email = mail()
    client.force_login(w["manager"])
    client.post(
        reverse("inbox_file", args=[email.pk]),
        {"tags": [tag("Parking").pk], "new_tag": "Manager made"},
    )
    assert state_of(email) == InboxState.INBOX
    assert not InboxTag.objects.filter(name_key="manager made").exists()
    client.post(reverse("inbox_file", args=[email.pk]), {"tags": [tag("Parking").pk]})
    assert state_of(email) == InboxState.FILED


def test_bulk_file_with_tags_across_people(client, w):
    a = mail(sender="pat@owners.example", people=[w["person_a"]])
    b = mail(sender="sam@owners.example", people=[w["person_b"]])
    c = mail()
    client.force_login(w["board"])
    client.post(
        reverse("inbox_bulk"),
        {
            "step": "file_tags",
            "emails": [a.pk, b.pk, c.pk],
            "tags": [tag("Snow removal").pk, tag("Common areas").pk],
            "view": "held",
        },
    )
    tags = inbox_tags.current_tags([a, b, c])
    for e in (a, b, c):
        assert state_of(e) == InboxState.FILED
        assert [t.name for t in tags[e.pk]] == ["Common areas", "Snow removal"]
    assert AuditEvent.objects.filter(action="inbox.filed").count() == 3


def test_bulk_file_one_bad_email_never_stops_the_rest(client, w):
    done = mail()
    inbox_ui.file_email(done, w["board"], tags=[tag("Other")])
    fine = mail()
    results = __import__("comms.inbox_filing", fromlist=["x"]).file_many(
        [done, fine], w["board"], tags=[tag("Parking")]
    )
    assert {r.email_id: r.ok for r in results} == {done.pk: False, fine.pk: True}


def test_create_tag_from_the_list_keeps_the_ticks(client, w):
    a, b = mail(), mail()
    client.force_login(w["board"])
    response = client.post(
        reverse("inbox_bulk"),
        {"step": "create_tag", "emails": [a.pk, b.pk], "new_tag": "Pool gate", "view": "unsorted"},
    )
    html = response.content.decode()
    assert response.status_code == 200
    new = tag("Pool gate")
    for e in (a, b):
        box = html[html.index(f'data-testid="inbox-select-{e.pk}"') - 150 :]
        assert " checked" in box[:220]
    # The tag's own checkbox: an email's hidden id can share the number.
    chip = html[html.index(f'name="tags" value="{new.pk}"') :]
    assert " checked" in chip[:60]


def test_create_tag_by_json_for_the_picker(client, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("inbox_tag_create"), {"name": "Geese"}, HTTP_ACCEPT="application/json"
    )
    assert response.json()["name"] == "Geese" and response.json()["created"] is True
    response = client.post(
        reverse("inbox_tag_create"), {"name": "<x>"}, HTTP_ACCEPT="application/json"
    )
    assert response.status_code == 400 and "error" in response.json()


@pytest.mark.parametrize("who", ["manager", "auditor", "owner_a"])
def test_create_from_the_list_refused_for_others(client, w, who):
    a = mail()
    client.force_login(w[who])
    response = client.post(
        reverse("inbox_bulk"),
        {"step": "create_tag", "emails": [a.pk], "new_tag": "Nope", "view": "unsorted"},
    )
    assert response.status_code in (200, 403)
    assert not InboxTag.objects.filter(name_key="nope").exists()


def test_retag_keeps_the_history(client, w):
    email = mail()
    inbox_ui.file_email(email, w["board"], tags=[tag("Parking")])
    client.force_login(w["manager"])
    client.post(reverse("inbox_retag", args=[email.pk]), {"tags": [tag("Legal").pk]})
    assert [t.name for t in inbox_tags.current_tags([email])[email.pk]] == ["Legal"]
    with system_access("t"):
        kinds = list(
            InboxAction.objects.filter(email=email)
            .order_by("at", "id")
            .values_list("kind", flat=True)
        )
        assert kinds == [InboxActionKind.FILE, InboxActionKind.RETAG]
        assert InboxActionTag.objects.filter(action__email=email).count() == 2
    assert AuditEvent.objects.filter(action="inbox.retagged").exists()


def test_retag_refused_before_filing(w):
    with pytest.raises(inbox_tags.TagError):
        inbox_tags.retag(mail(), [tag("Legal")], w["board"])


# --- Filed: chips, counts, filter, search ------------------------------------------------------


def test_filed_counts_filter_and_no_tag(client, w):
    a, b, c = mail(subject="Plow late"), mail(subject="Plow again"), mail(subject="Before tags")
    inbox_ui.file_email(a, w["board"], tags=[tag("Snow removal")])
    inbox_ui.file_email(b, w["board"], tags=[tag("Snow removal"), tag("Parking")])
    inbox_ui.file_email(c, w["board"])  # filed before tags existed
    client.force_login(w["board"])
    html = client.get(reverse("inbox") + "?view=filed").content.decode()
    snow, parking = tag("Snow removal"), tag("Parking")
    assert f'data-testid="tag-count-{snow.pk}">Snow removal (2)' in html
    assert f'data-testid="tag-count-{parking.pk}">Parking (1)' in html
    assert 'data-testid="tag-count-none">No tag (1)' in html
    assert f'data-testid="row-tags-{b.pk}"' in html
    html = client.get(reverse("inbox") + f"?view=filed&tag={parking.pk}").content.decode()
    assert "Plow again" in html and "Plow late" not in html
    html = client.get(reverse("inbox") + "?view=filed&tag=none").content.decode()
    assert "Before tags" in html and "Plow" not in html


def test_tag_names_are_searchable(client, w):
    a = mail(subject="Unrelated words")
    inbox_ui.file_email(a, w["board"], tags=[tag("Trash and recycling")])
    client.force_login(w["board"])
    html = client.get(reverse("inbox") + "?view=filed&q=recycling").content.decode()
    assert "Unrelated words" in html


def test_filing_under_an_item_may_carry_tags(w):
    from comms.inbox_filing import file_under
    from comms.models import Event

    with system_access("test"):
        event = Event.objects.create(
            title="Fall fair", starts_at=timezone.now(), created_by=w["board"]
        )
    e = mail()
    file_under([e], w["board"], kind="event", subject_id=event.pk, tags=[tag("Social events")])
    assert [t.name for t in inbox_tags.current_tags([e])[e.pk]] == ["Social events"]


def test_tag_picker_is_phone_friendly():
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    rule = css[css.index(".tag-chip {") :]
    assert "min-height: 44px" in rule[: rule.index("}")]


def test_full_width_names_match_their_plain_twin(w):
    t, created = inbox_tags.create_tag(
        "\uff2c\uff45\uff47\uff41\uff4c", w["board"]
    )  # full-width "Legal"
    assert not created and t == tag("Legal")


def test_tag_search_matches_current_tags_only(client, w):
    email = mail(subject="Retagged one")
    inbox_ui.file_email(email, w["board"], tags=[tag("Legal")])
    inbox_tags.retag(email, [tag("Insurance")], w["board"])
    client.force_login(w["board"])
    assert (
        "Retagged one" not in client.get(reverse("inbox") + "?view=filed&q=legal").content.decode()
    )
    assert (
        "Retagged one" in client.get(reverse("inbox") + "?view=filed&q=insurance").content.decode()
    )


def test_a_new_tag_typed_while_filing_is_said_plainly(client, w):
    email = mail()
    client.force_login(w["board"])
    response = client.post(reverse("inbox_file", args=[email.pk]), {"new_tag": "Geese"})
    msgs = [str(m) for m in response.wsgi_request._messages]
    assert any("Tag \u201cGeese\u201d created." in m for m in msgs)


def test_no_tag_is_made_when_the_item_is_refused(client, w):
    from operations import services as ops

    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    own = ops.submit_request(
        lot=lot, request_type="maintenance", subject="Mine", description="x", actor=board_owner
    )
    client.force_login(board_owner)
    client.post(
        reverse("inbox_bulk"),
        {"step": "file", "emails": [mail().pk], "item": f"request:{own.pk}", "new_tag": "Orphan"},
    )
    assert not InboxTag.objects.filter(name_key="orphan").exists()
