"""0.73.0 (owner 2026-12-04): the Inbox email page and "File under…".

- "Link to a person" only when no person is known for the sender's address,
  or several share it (then only those to pick from).
- "Add to an item" only when the matched person or their homes have an item;
  a picker of their items (open only until "Show closed"); with no matched
  person a search by home, person or title. Cross-owner items are never
  offered to someone who cannot see them, and forcing one is 404.
- "File under…" from the list: several emails, from different people, under
  one item of any kind; one bad email never stops the rest; junk-deleted
  mail refused; board and manager only; never the actor's own household;
  audit per email by ids only. Fictional data only.
"""

from __future__ import annotations

import itertools

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_filing, inbox_ui
from comms.models import (
    Event,
    InboundEmail,
    InboundEmailPerson,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxState,
    ThreadMessage,
)
from community.models import ContactMethod, ContactMethodKind, Person, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db
DOMAIN = "oakcreek.example"
_n = itertools.count(1)


@pytest.fixture(autouse=True)
def inbox_on(monkeypatch):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    monkeypatch.setattr(inbox_ui, "_reply_address", lambda: f"board@{DOMAIN}")


@pytest.fixture
def w():
    from operations import services as ops

    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner_a = make_member(lots=[lot_a], email="pat@owners.example")
    owner_b = make_member(lots=[lot_b], email="sam@owners.example")
    board = make_member(board=True)
    board_at_a = make_member(board=True, lots=[lot_a], email="lee@owners.example")
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    req_a = ops.submit_request(
        lot=lot_a,
        request_type="maintenance",
        subject="Gate squeaks",
        description="x",
        actor=owner_a,
    )
    old_a = ops.submit_request(
        lot=lot_a, request_type="maintenance", subject="Old leak", description="x", actor=owner_a
    )
    with system_access("test"):
        type(old_a).objects.filter(pk=old_a.pk).update(state="closed")
    req_b = ops.submit_request(
        lot=lot_b,
        request_type="maintenance",
        subject="Bravo mailbox",
        description="x",
        actor=owner_b,
    )
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "person_a": _person(owner_a),
        "person_b": _person(owner_b),
        "board": board,
        "board_at_a": board_at_a,
        "manager": manager,
        "auditor": auditor,
        "arc": arc,
        "req_a": req_a,
        "old_a": old_a,
        "req_b": req_b,
    }


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def mail(
    *, sender="stranger@else.example", people=(), auth=InboxAuth.CHECKED, subject="Hi", topic=None
):
    n = next(_n)
    with system_access("test"):
        email = InboundEmail.objects.create(
            dedupe=f"f{n}",
            message_id=f"<f{n}@x>",
            sender_address=sender,
            sender_name="Someone",
            sender_hash=f"fh{n}",
            to_address=f"board@{DOMAIN}",
            subject=subject,
            text=f"Body {n}",
            received_at=timezone.now(),
            auth=auth,
            state=InboxState.INBOX,
            hold=InboxHold.TOPIC
            if topic
            else (InboxHold.OTHER if not people else InboxHold.NO_MATCH),
            topic=topic,
            topic_kind=topic.kind if topic else "",
        )
        for p in people:
            InboundEmailPerson.objects.create(email=email, person=p)
    return email


def _page(client, user, email, query=""):
    client.force_login(user)
    response = client.get(reverse("inbox_email", args=[email.pk]) + query)
    assert response.status_code == 200
    return response.content.decode()


# --- "Link to a person" ----------------------------------------------------------------------


def test_link_hidden_when_the_address_is_known_for_one_person(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    html = _page(client, w["board"], email)
    assert 'data-testid="inbox-link"' not in html
    assert "Link to a person" not in html
    assert 'data-testid="email-people"' in html and w["person_a"].display_name in html
    # Owner 2026-12-04 (review F6): "Not this person?" opens the same picker.
    fold = html[html.index('data-testid="not-this-person"') :]
    fold = fold[: fold.index("</details>")]
    assert w["person_b"].display_name in fold and 'name="person"' in fold


def test_not_this_person_links_the_real_writer_never_as_them(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    client.force_login(w["board"])
    client.post(reverse("inbox_link", args=[email.pk]), {"person": w["person_b"].pk})
    with system_access("t"):
        row = InboundEmailPerson.objects.get(email=email, person=w["person_b"])
    assert row.linked_by_id == w["board"].pk
    from comms.inbox_receive import may_write_as

    assert not may_write_as(email, w["person_b"])


def test_link_hidden_and_from_shown_when_known_but_not_matched_at_import(client, w):
    email = mail(sender="pat@owners.example")  # saved after import: no matched row
    html = _page(client, w["board"], email)
    assert "Link to a person" not in html
    assert w["person_a"].display_name in html[html.index('data-testid="email-people"') :]


def test_link_shown_for_an_unknown_sender_with_everyone_to_pick(client, w):
    html = _page(client, w["board"], mail())
    assert 'data-testid="inbox-link"' in html
    select = html[html.index('id="link-person"') :]
    select = select[: select.index("</select>")]
    assert w["person_a"].display_name in select and w["person_b"].display_name in select


def test_link_shown_when_several_share_the_address_with_only_them(client, w):
    with system_access("test"):
        ContactMethod.objects.create(
            person=w["person_b"], kind=ContactMethodKind.EMAIL, value="pat@owners.example"
        )
    email = mail(sender="pat@owners.example", people=[w["person_a"], w["person_b"]])
    html = _page(client, w["board"], email)
    assert 'data-testid="inbox-link"' in html and "share this address" in html
    select = html[html.index('id="link-person"') :]
    select = select[: select.index("</select>")]
    assert select.count("<option") == 2
    assert w["person_a"].display_name in select and w["person_b"].display_name in select


# --- "Add to an item": the picker ------------------------------------------------------------


def test_picker_lists_only_the_persons_and_homes_items(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    html = _page(client, w["board"], email)
    assert 'data-testid="inbox-add"' in html
    assert f'data-testid="pick-request-{w["req_a"].pk}"' in html
    assert f'data-testid="pick-request-{w["req_b"].pk}"' not in html
    assert "Its number" not in html


def test_closed_items_hidden_until_show_closed(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    html = _page(client, w["board"], email)
    row = html[html.index(f'data-testid="pick-request-{w["old_a"].pk}"') - 60 :]
    assert 'class="pick is-closed"' in row[:80]
    assert 'data-testid="show-closed"' in html
    # Open items first.
    assert html.index(f"pick-request-{w['req_a'].pk}") < html.index(f"pick-request-{w['old_a'].pk}")
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    assert ".item-picker:not(:has(.show-closed:checked)) .pick.is-closed { display: none; }" in css


def test_add_to_an_item_offers_a_search_when_the_person_has_no_item(client, w):
    lot_c = LotFactory(street_address="3 Charlie Way")
    owner_c = make_member(lots=[lot_c], email="cy@owners.example")
    email = mail(sender="cy@owners.example", people=[_person(owner_c)])
    html = _page(client, w["board"], email)
    # Review F5: the panel stays, saying so, with a search for another item.
    assert 'data-testid="person-no-items"' in html and 'data-testid="item-search"' in html
    html = _page(client, w["board"], email, "?find=Bravo")
    assert f'data-testid="pick-request-{w["req_b"].pk}"' in html


def test_unmatched_sender_gets_a_search(client, w):
    email = mail()
    html = _page(client, w["board"], email)
    assert 'data-testid="item-search"' in html
    html = _page(client, w["board"], email, "?find=Bravo")
    assert f'data-testid="pick-request-{w["req_b"].pk}"' in html
    assert f'data-testid="pick-request-{w["req_a"].pk}"' not in html
    html = _page(client, w["board"], email, "?find=" + w["person_a"].display_name)
    assert f'data-testid="pick-request-{w["req_a"].pk}"' in html


def test_picking_an_item_adds_it_to_the_thread_as_the_person(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    client.force_login(w["board"])
    response = client.post(
        reverse("inbox_add", args=[email.pk]), {"item": f"request:{w['req_a'].pk}"}
    )
    assert response.status_code == 302
    with system_access("t"):
        msg = ThreadMessage.objects.get(inbound_email=email)
    assert msg.subject_id == w["req_a"].pk and msg.author_id == w["owner_a"].pk


def test_forcing_an_item_out_of_scope_is_404(client, w):
    from comms.models import InboxTopicAddress, InboxTopicKind

    topic = InboxTopicAddress.objects.create(
        local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
    )
    email = mail(topic=topic)
    client.force_login(w["arc"])
    response = client.post(
        reverse("inbox_add", args=[email.pk]), {"item": f"request:{w['req_b'].pk}"}
    )
    assert response.status_code == 404
    client.force_login(w["board"])
    response = client.post(reverse("inbox_add", args=[email.pk]), {"item": "request:999999"})
    assert response.status_code == 404


def test_picker_never_offers_the_actors_own_household(w):
    choices = inbox_filing.items_for_people([w["person_a"]], w["board_at_a"])
    assert choices == []
    assert inbox_filing.search("Alpha", w["board_at_a"]) == []


# --- "File under…" ---------------------------------------------------------------------------


def _bulk(client, user, ids, item, **extra):
    client.force_login(user)
    data = {"step": "file", "emails": [str(i) for i in ids], "item": item, "view": "unsorted"}
    data.update(extra)
    return client.post(reverse("inbox_bulk"), data)


def test_bulk_filing_across_people_with_partial_failures(client, w):
    from_a = mail(sender="pat@owners.example", people=[w["person_a"]])
    from_b = mail(sender="sam@owners.example", people=[w["person_b"]])
    stranger = mail()
    already = mail(subject="Already on a thread")
    inbox_filing.file_under([already], w["board"], kind="request", subject_id=w["req_b"].pk)
    response = _bulk(
        client,
        w["board"],
        [from_a.pk, from_b.pk, stranger.pk, already.pk],
        f"request:{w['req_a'].pk}",
    )
    assert response.status_code == 302
    with system_access("t"):
        on_thread = {
            m.inbound_email_id: m
            for m in ThreadMessage.objects.filter(
                subject_id=w["req_a"].pk, subject_kind="request", inbound_email__isnull=False
            )
        }
    assert set(on_thread) == {from_a.pk, from_b.pk, stranger.pk}
    # The owner of the item's home writes as themselves; anyone else is an internal note.
    assert on_thread[from_a.pk].author_id == w["owner_a"].pk and not on_thread[from_a.pk].internal
    note = on_thread[stranger.pk]
    assert note.internal and note.author_id == w["board"].pk
    assert note.body.startswith(
        "(Received by email from Someone <stranger@else.example> and filed by"
    )
    assert on_thread[from_b.pk].internal
    # The email already on a thread is refused, with its reason shown.
    msgs = [str(m) for m in response.wsgi_request._messages]
    assert any("Already on a thread" in m for m in msgs)
    # Audit: one event per filed email (3 here, 1 before), ids only.
    events = AuditEvent.objects.filter(action="inbox.add_to_thread")
    assert events.count() == 4
    for e in events:
        assert "@" not in str(e.metadata) and "Body" not in str(e.metadata)


def test_bulk_files_not_checked_mail_as_a_board_note_never_as_the_owner(client, w):
    """Owner 2026-12-04 (review F1): even from an address saved for the owner,
    an email the mail server could not check is the actor's internal note in
    bulk; opened on its own it can still be confirmed and posted as the owner."""
    unchecked = mail(
        sender="pat@owners.example", people=[w["person_a"]], auth=InboxAuth.NOT_CHECKED
    )
    assert __import__("comms.inbox_receive", fromlist=["x"]).may_write_as(unchecked, w["person_a"])
    _bulk(client, w["board"], [unchecked.pk], f"request:{w['req_a'].pk}")
    with system_access("t"):
        msg = ThreadMessage.objects.get(inbound_email=unchecked)
        assert msg.internal and msg.author_id == w["board"].pk
        assert InboxAction.objects.get(email=unchecked).kind == InboxActionKind.ADD_TO_ITEM
    assert msg.body.startswith("(Received by email from Someone <pat@owners.example> and filed by")
    # One by one, confirmed, it still goes on as the owner.
    single = mail(sender="pat@owners.example", people=[w["person_a"]], auth=InboxAuth.NOT_CHECKED)
    client.post(
        reverse("inbox_add", args=[single.pk]),
        {"item": f"request:{w['req_a'].pk}", "confirmed": "1"},
    )
    with system_access("t"):
        msg = ThreadMessage.objects.get(inbound_email=single)
        assert msg.author_id == w["owner_a"].pk and not msg.internal


def test_bulk_filing_under_an_item_without_a_thread(client, w):
    with system_access("test"):
        event = Event.objects.create(
            title="Pool opening", starts_at=timezone.now(), created_by=w["board"]
        )
    a, b = mail(), mail(sender="sam@owners.example", people=[w["person_b"]])
    _bulk(client, w["manager"], [a.pk, b.pk], f"event:{event.pk}")
    with system_access("t"):
        rows = InboxAction.objects.filter(kind=InboxActionKind.FILE_UNDER, subject_kind="event")
        assert {r.email_id for r in rows} == {a.pk, b.pk}
        assert all(r.state == InboxState.FILED for r in rows)
    assert AuditEvent.objects.filter(action="inbox.filed_under").count() == 2
    # Board side sees Related emails; the owner never does.
    client.force_login(w["board"])
    html = client.get(reverse("event_detail", args=[event.pk])).content.decode()
    assert 'data-testid="related-emails"' in html
    client.force_login(w["owner_a"])
    html = client.get(reverse("event_detail", args=[event.pk])).content.decode()
    assert 'data-testid="related-emails"' not in html
    # Filing again under the same item is refused per email, nothing duplicated.
    _bulk(client, w["board"], [a.pk], f"event:{event.pk}")
    with system_access("t"):
        assert InboxAction.objects.filter(kind=InboxActionKind.FILE_UNDER, email=a).count() == 1


def test_junk_deleted_mail_is_refused(w):
    junk = mail()
    with system_access("t"):
        InboxAction.objects.create(
            email=junk,
            kind=InboxActionKind.DELETE_JUNK,
            actor=w["board"],
            state=InboxState.JUNK_DELETED,
        )
    ok = mail()
    _obj, results = inbox_filing.file_under(
        [junk, ok], w["board"], kind="request", subject_id=w["req_a"].pk
    )
    outcome = {r.email_id: r.ok for r in results}
    assert outcome == {junk.pk: False, ok.pk: True}


@pytest.mark.parametrize("who", ["owner_a", "auditor", "arc"])
def test_bulk_filing_is_board_and_manager_only(client, w, who):
    email = mail()
    response = _bulk(client, w[who], [email.pk], f"request:{w['req_a'].pk}")
    assert response.status_code == 403
    with system_access("t"):
        assert not ThreadMessage.objects.filter(inbound_email=email).exists()


def test_bulk_filing_refuses_the_actors_own_household(client, w):
    email = mail()
    _bulk(client, w["board_at_a"], [email.pk], f"request:{w['req_a'].pk}")
    with system_access("t"):
        assert not ThreadMessage.objects.filter(inbound_email=email).exists()
    assert AuditEvent.objects.filter(outcome="denied").exists()


def test_bulk_filing_out_of_scope_item_is_404(client, w):
    email = mail()
    response = _bulk(client, w["board"], [email.pk], "request:999999")
    assert response.status_code == 404


def test_select_all_on_the_page_files_every_email(client, w):
    a, b = mail(), mail()
    client.force_login(w["board"])
    client.post(
        reverse("inbox_bulk"),
        {
            "step": "file",
            "all_on_page": "1",
            "page_ids": [str(a.pk), str(b.pk)],
            "item": f"request:{w['req_a'].pk}",
        },
    )
    with system_access("t"):
        assert ThreadMessage.objects.filter(inbound_email__in=[a, b]).count() == 2


def test_inbox_list_has_checkboxes_and_find_keeps_the_ticks(client, w):
    a, _b = mail(subject="First"), mail(subject="Second")
    client.force_login(w["board"])
    html = client.get(reverse("inbox") + "?view=unsorted").content.decode()
    assert f'data-testid="inbox-select-{a.pk}"' in html and 'data-testid="inbox-select-all"' in html
    assert 'data-testid="inbox-file-under"' in html
    response = client.post(
        reverse("inbox_bulk"),
        {"step": "find", "emails": [str(a.pk)], "find": "Gate", "view": "unsorted"},
    )
    html = response.content.decode()
    assert response.status_code == 200
    box = html[html.index(f'data-testid="inbox-select-{a.pk}"') - 120 :]
    assert " checked" in box[:200]
    assert f'data-testid="pick-request-{w["req_a"].pk}"' in html


def test_auditor_sees_no_checkboxes(client, w):
    mail()
    client.force_login(w["auditor"])
    html = client.get(reverse("inbox") + "?view=unsorted").content.decode()
    assert "inbox-select-all" not in html and "File under" not in html


def test_arc_reviewer_email_page_offers_only_what_they_may_act_on(client, w):
    from comms.models import InboxTopicAddress, InboxTopicKind

    topic = InboxTopicAddress.objects.create(
        local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
    )
    email = mail(sender="pat@owners.example", people=[w["person_a"]], topic=topic)
    html = _page(client, w["arc"], email)
    assert f"pick-request-{w['req_a'].pk}" not in html
    assert inbox_filing.search("Alpha", w["arc"], kinds=["request"]) == []


def test_picker_and_search_query_count_does_not_grow_with_rows(w, django_assert_max_num_queries):
    """Review F2: the per-row checks never query per row."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from operations import services as ops

    def measure():
        inbox_filing.items_for_people([w["person_a"]], w["board"])  # warm the role cache
        with CaptureQueriesContext(connection) as people:
            inbox_filing.items_for_people([w["person_a"]], w["board"])
        with CaptureQueriesContext(connection) as found:
            inbox_filing.search("Alpha", w["board"])
        return len(people), len(found)

    few = measure()
    for i in range(8):
        ops.submit_request(
            lot=w["lot_a"],
            request_type="maintenance",
            subject=f"Item {i}",
            description="x",
            actor=w["owner_a"],
        )
    many = measure()
    assert many == few
    with django_assert_max_num_queries(12):
        inbox_filing.items_for_people([w["person_a"]], w["board"])
    with django_assert_max_num_queries(25):
        inbox_filing.search("Alpha", w["board"])


def test_known_sender_can_still_find_another_item(client, w):
    email = mail(sender="pat@owners.example", people=[w["person_a"]])
    html = _page(client, w["board"], email, "?find=Bravo")
    assert f'data-testid="pick-request-{w["req_a"].pk}"' in html
    assert f'data-testid="pick-request-{w["req_b"].pk}"' in html


def test_more_than_fifty_selected_is_refused_with_a_message(client, w):
    emails = [mail() for _ in range(51)]
    response = _bulk(client, w["board"], [e.pk for e in emails], f"request:{w['req_a'].pk}")
    msgs = [str(m) for m in response.wsgi_request._messages]
    assert any("51 emails are selected" in m for m in msgs)
    with system_access("t"):
        assert not ThreadMessage.objects.filter(inbound_email__in=emails).exists()


def test_related_emails_hidden_in_homeowner_mode_and_one_load_per_page(client, w, rf):
    from comms.models import Event

    with system_access("test"):
        events = [
            Event.objects.create(title=f"E{i}", starts_at=timezone.now(), created_by=w["board"])
            for i in range(3)
        ]
    for ev in events:
        _bulk(client, w["board"], [mail().pk], f"event:{ev.pk}")
    request = rf.get("/")
    request.user = w["board"]
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    inbox_filing.related_emails("event", events[0], w["board"], request)
    with CaptureQueriesContext(connection) as c:
        for ev in events:
            assert len(inbox_filing.related_emails("event", ev, w["board"], request)) == 1
    assert len(c) == 0
    # Homeowner Mode: the card is not drawn (presentation only, D116).
    from core import my_items

    request = rf.get("/")
    request.user = w["board"]
    request.session = {}
    with mock_side(my_items.HOME):
        assert inbox_filing.related_emails("event", events[0], w["board"], request) == []


def mock_side(side):
    from unittest import mock

    return mock.patch("core.my_items.view_side", lambda request: side)


@pytest.mark.parametrize(
    ("state", "closed"), [("closed", True), ("completed", True), ("scheduled", False)]
)
def test_a_closed_work_order_is_closed_in_the_inbox(state, closed):
    from types import SimpleNamespace

    from comms.inbox_filing import _closed

    assert _closed("work_order", SimpleNamespace(state=state)) is closed
