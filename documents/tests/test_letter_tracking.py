"""Where a mailed board letter is (D-LETTER-TRACK, owner 2026-12-29): PostGrid is asked for
every piece of a letter mailed live; the letter's page, the list, My items and System status
show it; a piece that came back waits until a board member dealt with it. PostGrid is a
fake: nothing reaches the network. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import postgrid, print_mail
from comms.tests.test_print_mail import LIVE_KEY, TEST_KEY
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.scoping import system_access
from documents import board_letters as bl
from documents import letter_tracking as lt
from documents.models import BoardLetterTracking
from documents.tests.test_board_letters import (  # noqa: F401
    _at_high_security_level,
    board,
    board2,
    fake_postgrid,
    sign_all,
    signed,
)
from documents.tests.test_esign import fresh, name_of
from operations import services as ops

pytestmark = pytest.mark.django_db


@pytest.fixture
def mail(board, fake_postgrid, settings):  # noqa: F811
    """Mail a signed letter live."""
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Postage", actor=board)

    def send(letter, mail_class=bl.CERTIFIED):
        event = bl.mail_by_service(letter, actor=board, mail_class=mail_class, category=line)
        return event.provider_orders.split()

    return send


@pytest.fixture
def mailed(mail, signed):  # noqa: F811
    """A certified letter on its way: the letter, its certified and its First-Class order."""
    return (signed, *mail(signed))


def track(letter):
    return lt.of_letter(bl.state(letter))


def says(letter) -> list[str]:
    return [p.words for p in track(letter).pieces]


def page_of(client, user, letter) -> str:
    fresh(client, user)
    return client.get(reverse("board_letter", args=[letter.pk])).content.decode()


def mine(user) -> list[str]:
    return [i.title for i in items_for(user) if i.area == bl.AREA]


def test_a_letter_is_followed_until_it_is_delivered(client, board, mailed, fake_postgrid):  # noqa: F811
    letter, certified, regular = mailed
    assert says(letter) == ["Handed to PostGrid"] * 2
    first = print_mail.poll()
    assert (first["checked"], first["new"], first["failure"]) == (2, 2, "")
    assert print_mail.poll()["new"] == 0  # the same answer again adds nothing
    fake_postgrid.status = {
        certified: {
            "status": "processed_for_delivery",
            "trackingNumber": "9407 1000 0000 0000 0000 01",
            "carrierTracking": {"status": "In Transit"},
        },
        regular: {"status": "processed_for_delivery", "imbStatus": "entered_mail_stream"},
    }
    print_mail.poll()
    assert says(letter) == ["In transit", "Scanned by USPS"]
    page = page_of(client, board, letter)
    assert "tLabels=9407100000000000000001" in page and "Scanned by USPS" in page
    assert 'data-testid="letter-returned"' not in page
    fake_postgrid.status[certified]["carrierTracking"] = {"status": "delivered"}
    fake_postgrid.status[regular] = {"status": "completed"}
    print_mail.poll()
    assert says(letter) == ["Delivered", "Delivered (most likely)"]
    # A signed-for piece is done; First-Class mail can still come back.
    assert [order for _event, order in lt.open_orders()] == [regular]
    assert not any("L-" in title for title in mine(board))
    listed = client.get(reverse("board_letters")).content.decode()
    assert "Mailed: Delivered" in listed


def test_a_letter_that_came_back_waits_until_somebody_dealt_with_it(
    client,
    board,  # noqa: F811
    board2,  # noqa: F811
    mailed,
    fake_postgrid,  # noqa: F811
):
    letter, certified, regular = mailed
    fake_postgrid.status = {regular: {"status": "completed"}}
    print_mail.poll()
    fake_postgrid.status = {regular: {"status": "completed", "imbStatus": "returned_to_sender"}}
    print_mail.poll()
    title = f"Letter {letter.ref} did not reach its recipient: check the address"
    assert title in mine(board) and title in mine(board2)
    page = page_of(client, board, letter)
    assert 'data-testid="letter-returned"' in page and "Returned to the association" in page
    assert page.index('id="returned"') < page.index('data-testid="letter-done"')
    listed = client.get(reverse("board_letters")).content.decode()
    assert 'tone-danger">Returned to the association' in listed.split("Finished letters")[0]
    assert (
        f"{reverse('board_letter_signed', args=[letter.pk])}?send=1" in page
    )  # its attachment too

    # The other piece comes back after the page was opened: it is not dealt with by it.
    shown = track(letter).seen
    fake_postgrid.status[certified] = {"carrierTracking": {"status": "Refused"}}
    print_mail.poll()
    url = reverse("board_letter_action", args=[letter.pk])
    said = client.post(url, {"action": "returned_checked", "seen": shown}, follow=True)
    assert "Another piece of this letter still needs a look" in said.content.decode()
    assert [p.order_id for p in track(letter).waiting] == [certified]
    assert title in mine(board)
    client.post(url, {"action": "returned_checked", "seen": track(letter).seen})
    assert track(letter).waiting == [] and title not in mine(board)
    page = page_of(client, board, letter)
    listed = client.get(reverse("board_letters")).content.decode()
    assert 'tone-neutral">Refused by the recipient' in listed.split("Finished letters")[1]
    assert "Dealt with" in page and 'data-testid="letter-returned"' not in page
    events = AuditEvent.objects.filter(action="board_letter.returned_checked")
    assert [e.metadata for e in events] == [{"letter_id": letter.pk, "count": 1}] * 2
    with pytest.raises(bl.LetterError, match="Nothing of this letter"):
        lt.dealt_with(letter, actor=board, seen=shown)


def test_a_letter_postgrid_canceled_later_is_said_to_be_not_mailed(
    client,
    board,  # noqa: F811
    mailed,
    fake_postgrid,  # noqa: F811
):
    letter, certified, regular = mailed
    fake_postgrid.status = {o: {"status": "cancelled"} for o in (certified, regular)}
    print_mail.poll()
    assert says(letter) == ["Not mailed: PostGrid canceled it"] * 2
    assert f"PostGrid did not mail letter {letter.ref}" in mine(board)
    assert lt.open_orders() == []


def test_a_lost_letter_that_turns_up_needs_nothing(board, mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    fake_postgrid.status = {certified: {"carrierTracking": {"status": "lost"}}}
    print_mail.poll()
    assert says(letter)[0] == "Lost by USPS" and len(track(letter).waiting) == 1
    assert any(letter.ref in title for title in mine(board))
    fake_postgrid.status = {certified: {"carrierTracking": {"status": "delivered"}}}
    print_mail.poll()
    assert says(letter)[0] == "Delivered" and track(letter).waiting == []
    assert not any(letter.ref in title for title in mine(board))


def test_a_piece_dealt_with_as_undeliverable_asks_again_when_it_comes_back(
    client,
    board,  # noqa: F811
    mailed,
    fake_postgrid,  # noqa: F811
):
    letter, certified, _regular = mailed
    fake_postgrid.status = {certified: {"carrierTracking": {"status": "failure"}}}
    print_mail.poll()
    stale = track(letter).seen
    lt.dealt_with(letter, actor=board, seen=stale)
    assert not any(letter.ref in title for title in mine(board))
    fake_postgrid.status = {certified: {"carrierTracking": {"status": "return"}}}
    print_mail.poll()
    assert says(letter)[0] == "Returned to the association"
    assert any(letter.ref in title for title in mine(board))
    with pytest.raises(bl.LetterError):  # a page opened before it came back settles nothing
        lt.dealt_with(letter, actor=board, seen=stale)
    page = page_of(client, board, letter)
    assert 'data-testid="letter-returned"' in page and "Dealt with" not in page
    assert lt.dealt_with(letter, actor=board, seen=track(letter).seen) == 0
    assert track(letter).waiting == []  # the second time is kept too
    assert not any(letter.ref in title for title in mine(board))


def test_a_lost_piece_that_moves_again_needs_nothing(board, mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    for status, words, waits in (
        ("lost", "Lost by USPS", 1),
        ("in_transit", "In transit", 0),
        ("lost", "Lost by USPS", 1),
    ):
        fake_postgrid.status = {certified: {"carrierTracking": {"status": status}}}
        print_mail.poll()
        assert says(letter)[0] == words and len(track(letter).waiting) == waits
        assert any(letter.ref in title for title in mine(board)) is bool(waits)


def test_a_number_that_comes_later_opens_nothing_again(board, mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    lost = {"carrierTracking": {"status": "lost"}}
    fake_postgrid.status = {certified: lost}
    print_mail.poll()
    lt.dealt_with(letter, actor=board, seen=track(letter).seen)
    fake_postgrid.status = {certified: {**lost, "trackingNumber": "9407100000000000000004"}}
    print_mail.poll()
    assert track(letter).pieces[0].tracking == "9407100000000000000004"
    assert track(letter).waiting == [] and not any(letter.ref in t for t in mine(board))


def test_an_answer_without_a_status_hides_no_scan(mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    number = "9407100000000000000003"
    for carrier in ({"status": "in_transit"}, {}):
        fake_postgrid.status = {certified: {"trackingNumber": number, "carrierTracking": carrier}}
        print_mail.poll()
        assert says(letter)[0] == "In transit"


def test_a_status_that_comes_again_is_the_newest_one(mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    for status in ("in_transit", "held", "in_transit"):
        fake_postgrid.status = {certified: {"carrierTracking": {"status": status}}}
        print_mail.poll()
    assert says(letter)[0] == "In transit"
    # A number that comes later than its status is kept too.
    fake_postgrid.status[certified]["trackingNumber"] = "9407100000000000000002"
    print_mail.poll()
    assert track(letter).pieces[0].tracking == "9407100000000000000002"


def test_a_piece_the_carrier_canceled_asks_for_a_look(board, mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    fake_postgrid.status = {certified: {"carrierTracking": {"status": "cancelled"}}}
    print_mail.poll()
    assert says(letter)[0] == "Canceled by USPS" and len(track(letter).waiting) == 1
    assert any(letter.ref in title for title in mine(board))


def test_the_masked_copy_keeps_tracking_with_its_letter():
    from core import maskcopy

    masker = maskcopy._Masker("default", b"s" * 32)
    both = masker._ref("letter_aaaa1 letter_bbbb2").split(" ")
    assert both == [masker._ref("letter_aaaa1"), masker._ref("letter_bbbb2")]
    assert "aaaa" not in " ".join(both)


def test_a_returned_letter_handed_back_to_the_association_stays_returned(
    mailed,
    fake_postgrid,  # noqa: F811
):
    letter, certified, _regular = mailed
    with system_access("t"):
        event = bl.state(letter).end
        lt._keep(event, certified, lt.CARRIER, "return")
        lt._keep(event, certified, lt.CARRIER, "delivered")
    assert says(letter)[0] == "Returned to the association"
    assert len(track(letter).waiting) == 1


def test_the_guess_that_it_arrived_never_hides_the_carriers_word(mailed, fake_postgrid):  # noqa: F811
    letter, certified, _regular = mailed
    fake_postgrid.status = {
        certified: {"status": "completed", "carrierTracking": {"status": "held"}}
    }
    print_mail.poll()
    assert says(letter)[0] == "Held"


def test_only_live_letters_of_the_last_two_months_are_read(
    mailed,
    fake_postgrid,  # noqa: F811
    settings,
):
    settings.POSTGRID_API_KEY = TEST_KEY  # it can't see what the live key mailed
    asked = len(fake_postgrid.calls)
    assert print_mail.poll()["failure"] == "" and len(fake_postgrid.calls) == asked
    settings.POSTGRID_API_KEY = LIVE_KEY
    later = timezone.now() + datetime.timedelta(days=print_mail.POLL_DAYS + 1)
    with time_machine.travel(later):
        assert lt.open_orders() == []


def test_a_test_mode_send_is_not_followed(board, signed, fake_postgrid):  # noqa: F811
    bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert lt.open_orders() == [] and lt.of_letter(bl.state(signed)) is None


def test_one_piece_that_cannot_be_read_does_not_stop_the_other(
    mailed,
    fake_postgrid,  # noqa: F811
    monkeypatch,
):
    letter, certified, _regular = mailed
    real = postgrid.get_letter

    def get(order_id):
        if order_id == certified:
            raise postgrid.PostGridError("server", 500)
        return real(order_id)

    monkeypatch.setattr(postgrid, "get_letter", get)
    result = print_mail.poll()
    assert (result["checked"], result["failure"]) == (1, "server")
    assert says(letter) == ["Handed to PostGrid", "Accepted, waiting to print"]


def test_a_letter_to_a_board_member_is_dealt_with_by_another(
    client,
    board,  # noqa: F811
    board2,  # noqa: F811
    mail,
    fake_postgrid,  # noqa: F811
):
    home = LotFactory(street_address="45 Example Lane\nAnytown, PA 19380")
    theirs = make_member(board=True, lots=[home])
    letter = bl.create(
        actor=board,
        recipient_name=name_of(theirs),
        recipient_address=home.street_address,
        subject="Your fence",
        salutation="",
        body="Please call us.",
        closing="Sincerely,",
        certified_note=False,
        signers=[f"person:{board2.person.pk}"],
    )
    bl.agree(letter, actor=board2, version_number=1)
    sign_all(client, bl.send_for_signing(letter, actor=board), [board2])
    (order,) = mail(letter, bl.FIRST_CLASS)
    fake_postgrid.status = {order: {"imbStatus": "returned_to_sender"}}
    print_mail.poll()
    assert not any(letter.ref in title for title in mine(theirs))
    assert any(letter.ref in title for title in mine(board))
    page = page_of(client, theirs, letter)
    assert 'data-testid="returned-checked"' not in page and "another board member" in page
    with pytest.raises(bl.LetterError):
        lt.dealt_with(letter, actor=theirs, seen=track(letter).seen)
    assert track(letter).waiting
    assert lt.dealt_with(letter, actor=board, seen=track(letter).seen) == 0
    assert track(letter).waiting == []


def test_nobody_else_sees_or_marks_it(client, mailed, fake_postgrid):  # noqa: F811
    letter, _certified, regular = mailed
    fake_postgrid.status = {regular: {"imbStatus": "returned_to_sender"}}
    print_mail.poll()
    for user in (
        make_member(lots=[LotFactory()]),
        make_member(roles=[Role.MANAGER]),
        make_member(roles=[Role.AUDITOR]),
    ):
        fresh(client, user)
        assert client.get(reverse("board_letter", args=[letter.pk])).status_code == 404
        answer = client.post(
            reverse("board_letter_action", args=[letter.pk]),
            {"action": "returned_checked", "seen": track(letter).seen},
        )
        assert answer.status_code == 404
        assert not any(letter.ref in i.title for i in items_for(user))
    assert track(letter).waiting


def test_what_postgrid_said_is_never_changed(mailed):
    print_mail.poll()
    row = BoardLetterTracking.objects.first()
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE documents_boardlettertracking SET value = 'delivered'")
