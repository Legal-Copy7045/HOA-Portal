"""Owner 2026-12-08: "should this show who raised it so replies can be
addressed to the person". The board side (request.manage) sees who asked
(name and home) on the request page, the reply box, My items, the CSV export
and its staff emails; the owner-side emails greet each person by name, and a
household following a shared request gets them as followers. Owners never
see another person's name this way; Anonymous mode is unchanged."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from comms import threads
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.scoping import system_access
from operations import services

pytestmark = pytest.mark.django_db

RAISER = "Robin Askwell"  # fictional
CO_OWNER = "Casey Coowner"  # fictional


def _named(user, name):
    with system_access("test"):
        user.person.display_name = name
        user.person.save()
    user._display_name = None
    return user


@pytest.fixture
def w():
    lot = LotFactory(street_address="7 Wren Lane")
    owner = _named(make_member(lots=[lot]), RAISER)
    co_owner = _named(make_member(lots=[lot]), CO_OWNER)
    return {
        "lot": lot,
        "owner": owner,
        "co_owner": co_owner,
        "other": make_member(lots=[LotFactory()]),
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
    }


def _ask(w, *, shared=False):
    return services.submit_request(
        lot=w["lot"],
        request_type="general",
        subject="Gate code",
        description="Details",
        share_with_household=shared,
        actor=w["owner"],
    )


def test_board_and_manager_see_who_asked_on_the_page_and_reply_box(w, client):
    req = _ask(w)
    for user in (w["board"], w["manager"]):
        client.force_login(user)
        page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
        assert f"Asked by {RAISER}" in page
        assert "Replying to <strong>" + RAISER in page


def test_owners_never_see_the_name_header(w, client):
    req = _ask(w, shared=True)
    client.force_login(w["co_owner"])
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert "Asked by" not in page and "Replying to" not in page
    client.force_login(w["other"])
    assert client.get(reverse("request_detail", args=[req.pk])).status_code == 404


def test_shared_request_reply_box_names_the_followers(w, client):
    req = _ask(w, shared=True)
    client.force_login(w["board"])
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert f"{RAISER} (their household follows it too)" in page


def test_my_items_and_csv_name_who_asked(w, client):
    req = _ask(w)
    lines = [i.title for i in my_items.items_for(w["board"]) if i.area == "Owner requests"]
    assert any(RAISER in t and "7 Wren Lane" in t and f"#{req.pk}" in t for t in lines)
    client.force_login(w["board"])
    csv = client.get(reverse("requests") + "?export=csv")
    if csv.status_code == 302:  # D179: the board's list redirects; the CSV stays
        csv = client.get(reverse("requests") + "?export=csv", follow=True)
    body = b"".join(csv.streaming_content) if csv.streaming else csv.content
    assert b"Asked by" in body and RAISER.encode() in body


def test_staff_emails_say_who_asked(w, django_capture_on_commit_callbacks):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _ask(w)
    staff = [m for m in mail.outbox if w["board"].email in m.to]
    assert staff and f"Asked by {RAISER}." in staff[0].body


def test_owner_emails_greet_the_right_person(w, django_capture_on_commit_callbacks):
    req = _ask(w, shared=True)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", req, body="We will look", actor=w["board"])
    to_raiser = [m for m in mail.outbox if w["owner"].email in m.to]
    to_co = [m for m in mail.outbox if w["co_owner"].email in m.to]
    assert len(to_raiser) == 1 and len(to_co) == 1
    assert to_raiser[0].body.startswith(f"Hello {RAISER},")
    assert "your request" in to_raiser[0].subject.lower()
    assert to_co[0].body.startswith(f"Hello {CO_OWNER},")
    assert "shared with your household" in to_co[0].body
    # A follower's email never names the raiser, and neither has the other's address.
    assert RAISER not in to_co[0].body
    assert to_raiser[0].to == [w["owner"].email] and to_co[0].to == [w["co_owner"].email]
    assert "We will look" not in to_raiser[0].body


def test_anonymous_mode_still_hides_owners_from_each_other(w, client):
    from comms import thread_anonymity

    req = _ask(w, shared=True)
    thread_anonymity.turn_on("request", req, actor=w["board"])
    threads.post("request", req, body="From the raiser", actor=w["owner"])
    client.force_login(w["co_owner"])
    page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert "From the raiser" in page and RAISER not in page
    client.force_login(w["board"])
    board_page = client.get(reverse("request_detail", args=[req.pk])).content.decode()
    assert RAISER in board_page  # the board side's thread still names the writer
    assert "Asked by" not in board_page and "Replying to" not in board_page
    mail.outbox.clear()
    threads.post("request", req, body="Owner again", actor=w["owner"])
    assert all(RAISER not in m.body for m in mail.outbox)


def test_anonymous_mode_hides_who_asked_in_my_items_the_csv_and_the_inbox(w, client):
    """0.86.0 release review (B6): every board-side list routes the name through
    ``asker_name``: while the thread is in Anonymous mode none names the raiser."""
    from comms import inbox_one, thread_anonymity

    req = _ask(w)
    other = services.submit_request(
        lot=w["lot"],
        request_type="general",
        subject="Fence",
        description="Details",
        actor=w["co_owner"],
    )
    thread_anonymity.turn_on("request", req, actor=w["board"])
    lines = {i.title for i in my_items.items_for(w["board"]) if i.area == "Owner requests"}
    mine = next(t for t in lines if t.startswith(f"#{req.pk} "))
    assert RAISER not in mine and "7 Wren Lane" in mine
    assert any(CO_OWNER in t for t in lines if t.startswith(f"#{other.pk} "))
    client.force_login(w["board"])
    csv = client.get(reverse("requests") + "?export=csv", follow=True)
    body = (b"".join(csv.streaming_content) if csv.streaming else csv.content).decode()
    assert RAISER not in body and CO_OWNER in body
    rows = {r.pk: r for r in inbox_one.request_rows(w["board"])}
    assert rows[req.pk].who == "" and rows[other.pk].who == CO_OWNER


def test_the_closed_list_keeps_the_newest(w, monkeypatch):
    """0.86.0 release review (B5): past the list's limit the newest closed
    questions are kept, not the oldest."""
    from comms import inbox_one
    from operations.models import OwnerRequest

    made = []
    for n in range(3):
        req = services.submit_request(
            lot=w["lot"],
            request_type="general",
            subject=f"Closed {n}",
            description="Details",
            actor=w["owner"],
        )
        made.append(req.pk)
    with system_access("test"):
        OwnerRequest.objects.filter(pk__in=made).update(state="closed")
    monkeypatch.setattr(inbox_one, "LIST_MAX", 2)
    kept = [r.pk for r in inbox_one.request_rows(w["board"], closed=True)]
    assert kept == made[1:]  # the two newest, oldest first
