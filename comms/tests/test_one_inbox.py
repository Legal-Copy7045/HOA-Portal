"""D179 (owner 2026-12-08): one Inbox for owner questions and email.

"I think we should combine the Owner Questions and Problems, and Inbox feature
into one Inbox - the method of communication converges." Every role on the
page and its filters, cross-owner access, ARC reviewers see only ARC email,
the manager never decides, own matters (D65), records requests keep their
deadline in their own filter, email joining a question and the one-step
"Turn into an owner question", unmatched senders never treated as owners,
the old addresses, counts not doubled and the audit rows."""

from __future__ import annotations

import datetime
import itertools
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox_one
from comms.models import (
    InboundEmail,
    InboundEmailPerson,
    InboxAuth,
    InboxHold,
    InboxState,
    InboxTopicAddress,
    InboxTopicKind,
)
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core import my_items, navigation, policy
from core.models import FeatureSetting
from core.scoping import system_access
from governance import services as governance
from operations import services as operations
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db
_n = itertools.count(1)


def _feature(key: str, on: bool) -> None:
    FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": on})


@pytest.fixture
def world():
    _feature("inbox", True)
    _feature("records_requests", True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    lot_c = LotFactory(street_address="3 Charlie Way")
    owner_a = make_member(lots=[lot_a], email="pat@owners.example")
    owner_b = make_member(lots=[lot_b], email="sam@owners.example")
    # A board member who owns a home: their own household's matters (D65).
    board_owner = make_member(board=True, lots=[lot_c], email="kim@owners.example")
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    arc = make_member(roles=[Role.ARC_REVIEWER])
    with system_access("t"):
        arc_topic = InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
    return {
        "lot_a": lot_a,
        "lot_b": lot_b,
        "lot_c": lot_c,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "board_owner": board_owner,
        "board": board,
        "manager": manager,
        "auditor": auditor,
        "arc": arc,
        "arc_topic": arc_topic,
        "person_a": _person(owner_a),
        "person_c": _person(board_owner),
    }


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def mail(
    *,
    sender="stranger@else.example",
    people=(),
    subject="A question",
    topic=None,
    auth=InboxAuth.CHECKED,
    sender_hash=None,
    hold=InboxHold.OTHER,
    linked_by=None,
):
    n = next(_n)
    with system_access("t"):
        email = InboundEmail.objects.create(
            dedupe=f"one{n}",
            message_id=f"<one{n}@x>",
            sender_address=sender,
            sender_name="Someone",
            sender_hash=sender_hash or f"oh{n}",
            to_address="board@oakcreek.example",
            topic=topic,
            topic_kind=topic.kind if topic else "",
            subject=subject,
            text="Please help with the drain by my driveway.",
            received_at=timezone.now(),
            auth=auth,
            state=InboxState.INBOX,
            hold=hold,
        )
        for p in people:
            InboundEmailPerson.objects.create(email=email, person=p, linked_by=linked_by)
    return email


def question(world, owner="owner_a", lot="lot_a", subject="Streetlight out"):
    return operations.submit_request(
        lot=world[lot],
        request_type="maintenance",
        subject=subject,
        description="The light by the pond is out.",
        actor=world[owner],
    )


def page(client, user, **params):
    client.force_login(user)
    return client.get(reverse("inbox"), params)


def _rows(response) -> set[str]:
    return set(re.findall(r'data-testid="row-([a-z]+-\d+)"', response.content.decode()))


# --- Every role on the page and its filters --------------------------------------------------


@pytest.mark.parametrize(
    ("role", "status"),
    [
        ("board", 200),
        ("manager", 200),
        ("auditor", 200),
        ("arc", 200),
        ("owner_a", 403),
    ],
)
def test_every_role_on_the_inbox(client, world, role, status):
    assert page(client, world[role]).status_code == status


@pytest.mark.parametrize("key", ["needs", "mine", "owners", "vendors", "unmatched", "records"])
@pytest.mark.parametrize("role", ["board", "manager"])
def test_every_filter_opens_for_board_and_manager(client, world, role, key):
    key = {"unmatched": "unknown"}.get(key, key)  # D200: Unknown senders
    response = page(client, world[role], view=key)
    assert response.status_code == 200
    html = response.content.decode()
    assert f'data-testid="inbox-view-{key}"' in html
    assert 'data-testid="inbox-view-records"' in html


def test_auditor_reads_email_filters_but_no_owner_questions(client, world):
    req = question(world)
    response = page(client, world["auditor"], view="owners")
    html = response.content.decode()
    assert f"row-request-{req.pk}" not in _rows(response)
    assert 'data-testid="inbox-view-unknown"' in html
    assert 'data-testid="inbox-view-records"' not in html  # board and manager only
    assert "inbox_to_question" not in html


def test_arc_reviewer_sees_only_arc_email(client, world):
    req = question(world)
    arc_mail = mail(topic=world["arc_topic"], subject="My fence plans", hold=InboxHold.TOPIC)
    other = mail(subject="Not for the ARC")
    response = page(client, world["arc"])
    html = response.content.decode()
    assert 'data-testid="inbox-view-needs"' not in html  # the ARC views only, as before
    assert 'data-testid="inbox-view-t-arc"' in html
    assert "My fence plans" in html
    assert "Not for the ARC" not in html
    assert f"#{req.pk} " not in html
    # Asking for a filter does not widen it: still the ARC tab.
    html = page(client, world["arc"], view="owners").content.decode()
    assert "Not for the ARC" not in html and "Streetlight out" not in html
    client.force_login(world["arc"])
    assert client.get(reverse("inbox_email", args=[other.pk])).status_code == 404
    assert client.get(reverse("inbox_email", args=[arc_mail.pk])).status_code == 200
    assert client.get(reverse("request_detail", args=[req.pk])).status_code == 404


def test_feature_off_keeps_owner_questions_for_the_board(client, world):
    _feature("inbox", False)
    req = question(world)
    response = page(client, world["board"])
    assert response.status_code == 200
    assert f"request-{req.pk}" in _rows(response)
    html = response.content.decode()
    assert 'data-testid="inbox-view-unknown"' not in html  # no email filters
    assert 'data-testid="inbox-more"' not in html
    # Email alone needs the feature: as before D179.
    assert page(client, world["arc"]).status_code == 404
    assert page(client, world["auditor"]).status_code == 404
    assert page(client, world["board"], view="filed").status_code == 200  # owner questions


def test_email_folders_still_open(client, world):
    mail(subject="Junk offer")
    response = page(client, world["board"], view="unsorted")
    html = response.content.decode()
    assert response.status_code == 200
    assert "Junk offer" in html
    assert 'data-testid="inbox-views"' in html  # the filters stay on top


# --- What each filter holds --------------------------------------------------------------------


def test_needs_reply_holds_questions_and_email_but_not_records(client, world):
    req = question(world)
    waiting_on_owner = question(world, subject="Need a photo")
    with system_access("t"):
        OwnerRequest.objects.filter(pk=waiting_on_owner.pk).update(state="waiting")
    email = mail(people=[world["person_a"]])
    records = governance.submit_records_request(
        description="The 2025 minutes", actor=world["owner_a"]
    )
    rows = _rows(page(client, world["board"]))
    assert f"request-{req.pk}" in rows
    assert f"email-{email.pk}" in rows
    # Owner 2026-12-08: an old "waiting" request reads as In progress and
    # stays in Needs reply (nothing is the owner's turn any more).
    assert f"request-{waiting_on_owner.pk}" in rows
    assert f"records-{records.pk}" not in rows  # never without its deadline


def test_each_row_shows_where_it_came_from(client, world):
    req = question(world)
    email = mail(people=[world["person_a"]])
    html = page(client, world["board"]).content.decode()
    assert re.search(rf'data-testid="source-request-{req.pk}">Portal form<', html)
    assert re.search(rf'data-testid="source-email-{email.pk}">Email<', html)


def test_mine_is_assigned_questions_and_claimed_email(client, world):
    from comms import inbox_speed

    board = world["board"]
    req = question(world)
    other = question(world, subject="Not mine")
    operations.assign_request(req, _person(board), actor=board)
    email = mail(people=[world["person_a"]])
    inbox_speed.claim(email, board)
    rows = _rows(page(client, board, view="mine"))
    assert rows == {f"request-{req.pk}", f"email-{email.pk}"}
    assert f"request-{other.pk}" not in rows


def test_owners_vendors_and_unmatched_are_kept_apart(client, world):
    from operations.models import Vendor

    with system_access("t"):
        Vendor.objects.create(name="Green Lawns", email="office@greenlawns.example")
    tenant = make_member(email="lee@renters.example")
    owner_mail = mail(sender="pat@owners.example", people=[world["person_a"]])
    vendor_mail = mail(sender="office@greenlawns.example")
    tenant_mail = mail(sender="lee@renters.example", people=[_person(tenant)])
    stranger = mail(sender="nobody@else.example")
    owners = _rows(page(client, world["board"], view="owners"))
    vendors = _rows(page(client, world["board"], view="vendors"))
    unmatched = _rows(page(client, world["board"], view="unknown"))
    assert f"email-{owner_mail.pk}" in owners
    assert {f"email-{vendor_mail.pk}", f"email-{tenant_mail.pk}"} <= vendors
    assert f"email-{stranger.pk}" in unmatched
    # An unmatched sender is never an owner until matched.
    assert f"email-{stranger.pk}" not in owners | vendors
    assert f"email-{owner_mail.pk}" not in unmatched | vendors
    html = page(client, world["board"], view="unknown").content.decode()
    assert f'data-testid="role-email-{stranger.pk}">Unknown sender<' in html
    assert f'data-testid="match-{stranger.pk}"' in html  # match it to a person or home


def test_unmatched_sender_cannot_become_an_owner_question(client, world):
    stranger = mail(sender="pat@0wners.example", subject="Change my bank details")
    client.force_login(world["board"])
    html = client.get(reverse("inbox_email", args=[stranger.pk])).content.decode()
    assert 'data-testid="to-question"' not in html
    before = OwnerRequest.objects.unscoped("t").count()
    response = client.post(reverse("inbox_to_question", args=[stranger.pk]), follow=True)
    assert "cannot be turned into a question in one step" in response.content.decode()
    assert OwnerRequest.objects.unscoped("t").count() == before


def test_a_person_linked_by_hand_is_not_enough(client, world):
    # Linked by staff: the email is theirs on their history, never written in
    # their name (inbox.md, may_write_as).
    email = mail(people=[world["person_a"]], linked_by=world["board"])
    assert inbox_one.question_target(email, world["board"]) is None


def test_records_requests_keep_their_deadline(client, world):
    records = governance.submit_records_request(
        description="The 2025 minutes", actor=world["owner_a"]
    )
    response = page(client, world["board"], view="records")
    html = response.content.decode()
    assert f"records-{records.pk}" in _rows(response)
    assert "68 Pa.C.S. § 5316" in html
    text = re.search(rf'data-testid="due-{records.pk}">Records request · ([^<]+)<', html).group(1)
    if records.due_on:
        assert f"{records.due_on:%b %-d, %Y}" in text
    else:
        assert text == "No due date set"
    # The records request's own list and page are kept.
    client.force_login(world["board"])
    assert client.get(reverse("records_requests")).status_code == 200
    assert client.get(reverse("records_request_detail", args=[records.pk])).status_code == 200


def test_deadline_words():
    today = datetime.date(2026, 12, 8)
    assert inbox_one.deadline_words(None, today) == ("No due date set", "warning")
    assert inbox_one.deadline_words(today, today)[1] == "danger"
    assert inbox_one.deadline_words(today - datetime.timedelta(days=2), today) == (
        "Past due since Dec 6, 2026 (2 days)",
        "danger",
    )
    assert inbox_one.deadline_words(today + datetime.timedelta(days=2), today)[1] == "warning"
    assert inbox_one.deadline_words(today + datetime.timedelta(days=20), today)[1] == "neutral"


def test_search_finds_questions_and_email(client, world):
    req = question(world, subject="Pothole on Bravo")
    email = mail(subject="Pothole photos")
    question(world, subject="Something else")
    rows = _rows(page(client, world["board"], q="pothole"))
    assert rows == {f"request-{req.pk}", f"email-{email.pk}"}
    assert _rows(page(client, world["board"], q=f"#{req.pk}")) == {f"request-{req.pk}"}


# --- Joining email and questions ----------------------------------------------------------------


def test_email_on_a_question_joins_it_and_is_counted_once(client, world):
    from comms import inbox

    board = world["board"]
    req = question(world)
    email = mail(sender="pat@owners.example", people=[world["person_a"]])
    assert my_items.nav_counts(board)["inbox"] == 2  # the question and the email
    inbox.add_to_thread(email, board, kind="request", subject_id=req.pk)
    counts = my_items.nav_counts(board)
    assert counts["inbox"] == 1  # one conversation, once
    assert "requests" not in counts
    response = page(client, board)
    assert _rows(response) == {f"request-{req.pk}"}
    html = response.content.decode()
    sources = re.findall(rf'data-testid="source-request-{req.pk}">([^<]+)<', html)
    assert sources == ["Portal form", "Email"]
    client.force_login(board)
    detail = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert ">Email</span>" in detail and ">Portal form</span>" in detail


def test_turn_an_owners_email_into_a_question_in_one_step(client, world):
    board = world["board"]
    email = mail(sender="pat@owners.example", people=[world["person_a"]], subject="Drain")
    client.force_login(board)
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="to-question"' in html
    response = client.post(reverse("inbox_to_question", args=[email.pk]))
    from django.contrib.messages import get_messages

    assert [str(m) for m in get_messages(response.wsgi_request)][:1] == [
        "Turned into an owner question. The email is part of it; reply here and the owner "
        "is told their usual way."
    ]
    req = OwnerRequest.objects.unscoped("t").get(subject="Drain")
    assert response.status_code == 302
    assert response["Location"] == reverse("request_detail", args=[req.pk])
    assert req.lot == world["lot_a"] and req.requested_by == world["owner_a"]
    from comms.inbox import current_state

    assert current_state(email) == InboxState.ON_THREAD
    events = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"inbox.to_question", "inbox.new_item"} <= events
    row = AuditEvent.objects.filter(action="inbox.to_question").get()
    assert row.metadata == {"email_id": email.pk, "item_id": req.pk}
    # Shown as made from an email; no longer waiting as email.
    assert _rows(page(client, board)) == {f"request-{req.pk}"}
    detail = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert ">Email</span>" in detail
    # Twice is refused: it no longer waits.
    response = client.post(reverse("inbox_to_question", args=[email.pk]), follow=True)
    assert "cannot be turned into a question" in response.content.decode()


def test_manager_turns_email_into_a_question_but_decides_nothing(client, world):
    manager = world["manager"]
    email = mail(sender="pat@owners.example", people=[world["person_a"]], subject="Gate")
    client.force_login(manager)
    assert client.post(reverse("inbox_to_question", args=[email.pk])).status_code == 302
    assert OwnerRequest.objects.unscoped("t").filter(subject="Gate").exists()
    # The manager drafts and reads but never decides.
    for decision in ("inbox.purge", "inbox.purge_approve", "inbox.save_address_approve"):
        assert not policy.can(manager, decision)
    html = page(client, manager).content.decode()
    listing = html.split('data-testid="inbox-list"', 1)[1].split("</section>", 1)[0]
    assert "<form" not in listing  # the list itself acts on nothing


def test_auditor_and_arc_reviewer_cannot_turn_email_into_a_question(client, world):
    email = mail(sender="pat@owners.example", people=[world["person_a"]])
    for role in ("auditor", "arc"):
        client.force_login(world[role])
        assert client.post(reverse("inbox_to_question", args=[email.pk])).status_code in (
            403,
            404,
        )
    assert not OwnerRequest.objects.unscoped("t").exists()


def test_own_household_email_is_refused_and_audited(client, world):
    board_owner = world["board_owner"]
    email = mail(sender="kim@owners.example", people=[world["person_c"]])
    assert inbox_one.question_target(email, board_owner) is None
    client.force_login(board_owner)
    html = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="to-question"' not in html
    response = client.post(reverse("inbox_to_question", args=[email.pk]), follow=True)
    assert "your own household" in response.content.decode()
    assert not OwnerRequest.objects.unscoped("t").exists()
    refusal = AuditEvent.objects.filter(action="policy.own_matter_refused").last()
    assert refusal is not None and refusal.metadata["action"] == "to_question"
    # Another board member may.
    client.force_login(world["board"])
    assert client.post(reverse("inbox_to_question", args=[email.pk])).status_code == 302


def test_own_households_question_is_marked_on_the_list(client, world):
    own = question(world, owner="board_owner", lot="lot_c", subject="My own fence")
    html = page(client, world["board_owner"], view="owners").content.decode()
    assert f'data-testid="own-request-{own.pk}"' in html
    html = page(client, world["board"], view="owners").content.decode()
    assert f'data-testid="own-request-{own.pk}"' not in html


# --- Cross-owner access ------------------------------------------------------------------------


def test_owners_reach_nothing_of_the_board_inbox(client, world):
    req_b = question(world, owner="owner_b", lot="lot_b")
    email = mail(sender="sam@owners.example", people=[_person(world["owner_b"])])
    client.force_login(world["owner_a"])
    assert client.get(reverse("inbox")).status_code == 403
    assert client.get(reverse("inbox"), {"f": "records"}).status_code == 403
    assert client.get(reverse("request_detail", args=[req_b.pk])).status_code == 404
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code in (403, 404)
    assert client.post(reverse("inbox_to_question", args=[email.pk])).status_code in (403, 404)
    # The homeowner side is unchanged: My requests, their own question only.
    req_a = question(world)
    html = client.get(reverse("requests"), {"mine": "1"}).content.decode()
    assert "Streetlight out" in html
    assert client.get(reverse("request_detail", args=[req_a.pk])).status_code == 200


# --- Old addresses, menus and counts -----------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "target"),
    [
        ({}, "?view=owners"),
        ({"assigned": "1"}, "?view=mine"),
        ({"show": "closed"}, "?view=owners&closed=1"),
        ({"q": "drain"}, "?view=owners&q=drain"),
    ],
)
def test_old_requests_address_redirects_to_the_inbox(client, world, params, target):
    client.force_login(world["board"])
    response = client.get(reverse("requests"), params)
    assert response.status_code == 302
    assert response["Location"] == reverse("inbox") + target


def test_csv_download_and_owner_side_stay(client, world):
    question(world)
    client.force_login(world["board"])
    response = client.get(reverse("requests"), {"export": "csv"})
    assert response.status_code == 200
    assert "text/csv" in response["Content-Type"]
    client.force_login(world["owner_a"])
    assert client.get(reverse("requests"), {"mine": "1"}).status_code == 200


def test_closed_questions_under_owners(client, world):
    req = question(world)
    with system_access("t"):
        OwnerRequest.objects.filter(pk=req.pk).update(state="closed")
    assert f"request-{req.pk}" not in _rows(page(client, world["board"], view="owners"))
    assert f"request-{req.pk}" in _rows(page(client, world["board"], view="owners", closed="1"))


def _labels(client, user) -> list[str]:
    client.force_login(user)
    response = client.get(reverse("my_items"))
    sections = response.context["nav"]["sections"]
    return [i["label"] for s in sections for i in navigation.entries(s)]


def test_one_inbox_entry_and_no_owner_questions_entry(client, world):
    for role in ("board", "manager"):
        labels = _labels(client, world[role])
        assert labels.count("Inbox") == 1
        assert "Owner questions and problems" not in labels
    assert "Inbox" in _labels(client, world["arc"])
    assert "Inbox" not in _labels(client, world["owner_a"])
    _feature("inbox", False)
    assert "Inbox" in _labels(client, world["board"])
    assert "Inbox" not in _labels(client, world["arc"])  # email only: needs the feature


def test_a_question_page_marks_the_inbox_current(client, world):
    req = question(world)
    client.force_login(world["board"])
    response = client.get(reverse("request_detail", args=[req.pk]))
    current = [
        i["label"]
        for s in response.context["nav"]["sections"]
        for i in navigation.entries(s)
        if i.get("current")
    ]
    assert current == ["Inbox"]
    assert 'href="/board/inbox/?view=owners">Inbox</a>' in response.content.decode()


def test_counts_each_conversation_once(world):
    board = world["board"]
    question(world)
    # Two emails of one conversation (same sender, same subject) count once.
    mail(sender="pat@owners.example", sender_hash="same", subject="Fence")
    mail(sender="pat@owners.example", sender_hash="same", subject="Re: Fence")
    counts = my_items.nav_counts(board)
    assert my_items.inbox_waiting(board) == 1
    assert counts["inbox"] == 2  # one question, one email conversation
    assert counts.get("requests", 0) == 0
    owner_items = [i for i in my_items.items_for(board) if i.area == "Owner requests"]
    assert len(owner_items) == 1 and owner_items[0].nav == "inbox"


def test_claimed_conversation_counts_once_for_its_holder(rf, world):
    from comms import inbox_speed

    board = world["board"]
    first = mail(sender="pat@owners.example", sender_hash="same", subject="Fence")
    mail(sender="pat@owners.example", sender_hash="same", subject="Re: Fence")
    inbox_speed.claim(first, board)
    request = rf.get("/")
    request.user = board
    assert my_items.inbox_waiting(board, request) == 1
    assert request._inbox_claims["mine"] == 1 and request._inbox_claims["nobody"] == 0


def test_hub_tile_is_one_inbox(client, world):
    client.force_login(world["board"])
    html = client.get(reverse("association_hub")).content.decode()
    assert ">Inbox" in html
    assert "Owner questions and problems" not in html
