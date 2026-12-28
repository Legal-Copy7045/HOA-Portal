# ruff: noqa: F811
"""A sale moved or called off while the pre-launch message hold is on.
Fictional data only."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import mailhold, mailhold_release
from comms.models import HeldMessage
from comms.tests.test_mailhold_release import production  # noqa: F401
from community import sale_change, transfer_flow
from community.models import Lot
from community.tests.factories import LotFactory, make_member
from community.tests.test_fr_sale_hold import _open_mail
from community.tests.test_sale_change_records import EXEMPT
from community.tests.test_transfer_flow import _fresh_client

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


@pytest.fixture
def done(production, django_capture_on_commit_callbacks):
    from community import services

    today = timezone.localdate()
    board = make_member(board=True, mfa=True)
    board2 = make_member(board=True, mfa=True)
    lot = LotFactory(street_address="12 Juniper Court")
    seller = make_member(lots=[lot], mfa=True, since=today - 400 * DAY)
    buyer = make_member(mfa=True)
    services.transfer_lot(
        lot,
        new_owners=[buyer.person],
        transfer_date=today + 9 * DAY,
        actor=board,
        contribution=EXEMPT,
    )
    assert mailhold.active()
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        out = sale_change.change(lot, to=None, expected=today + 9 * DAY, actor=board)
    return {"board": board, "board2": board2, "seller": seller, "buyer": buyer, "out": out}


def _sent():
    return [m for m in mail.outbox if "called off" in m.subject]


def test_the_board_is_not_told_that_a_held_notice_was_emailed(done):
    assert not _sent()
    assert HeldMessage.objects.filter(channel="email").exists()
    assert done["out"]["told"] == []
    names = {done[k].person.display_name for k in ("seller", "buyer")}
    assert set(done["out"]["held"]) == names


def test_the_page_says_the_emails_are_not_sent_yet(production, client):
    from community import services

    today = timezone.localdate()
    board = make_member(board=True, mfa=True)
    lot = LotFactory(street_address="14 Juniper Court")
    make_member(lots=[lot], mfa=True, since=today - 400 * DAY)
    services.transfer_lot(
        lot,
        new_owners=[make_member(mfa=True).person],
        transfer_date=today + 9 * DAY,
        actor=board,
        contribution=EXEMPT,
    )
    _fresh_client(client, board)
    data = {
        "action": "call_off",
        "tell": "1",
        "expected": (today + 9 * DAY).isoformat(),
        "account": sale_change.latest(lot).account.pk,
    }
    page = client.post(reverse("lot_sale_change", args=[lot.pk]), data, follow=True)
    words = page.content.decode()
    assert "Not sent yet: the email to" in words and "Emailed:" not in words


def test_a_held_notice_not_sent_is_asked_of_the_board(done, client):
    _open_mail(done, "none")
    assert not _sent()
    items = transfer_flow.forwarding_items(done["board"])
    assert len(items) == 2 and all("is called off" in i.title for i in items)
    # The board tells them another way and says so; the line goes.
    lot = Lot.objects.unscoped("t").get(street_address="12 Juniper Court")
    _fresh_client(client, done["board"])
    for who in ("seller", "buyer"):
        url = reverse("lot_transfer_forward", args=[lot.pk, done[who].person.pk])
        assert "called off" in client.get(url).content.decode()
        waiting = len(transfer_flow.forwarding_items(done["board"]))
        for old in ({"news": "2020-01-01"}, {"address": "1 Elm St"}):  # an outdated page
            assert client.post(url, old, follow=True).status_code == 200
            assert len(transfer_flow.forwarding_items(done["board"])) == waiting
        assert 'name="news" value="called_off"' in client.get(url).content.decode()
        assert client.post(url, {"news": "called_off"}).status_code == 302
    assert not transfer_flow.forwarding_items(done["board"])
    # An owner never reaches that page.
    _fresh_client(client, done["seller"])
    assert client.get(url).status_code in (403, 404)


def test_a_held_notice_chosen_is_sent_to_both(done, django_capture_on_commit_callbacks):
    release = _open_mail(done, "all")
    with django_capture_on_commit_callbacks(execute=True):
        mailhold_release.run(release.pk)
    assert {m.to[0] for m in _sent()} == {done["seller"].email, done["buyer"].email}
    lot = Lot.objects.unscoped("t").get(street_address="12 Juniper Court")
    assert not sale_change.not_emailed(lot.pk, done["seller"].person.pk)


def test_after_sixty_days_a_moved_sale_is_never_said_to_be_called_off(production):
    """The hold drops an email after 60 days: the line still names the sale's day, asks for
    each of two owners who share an address, and goes once a later email reaches them."""
    import time_machine

    from comms.models import MailHold
    from community import services

    board = make_member(board=True, mfa=True)
    lot = LotFactory(street_address="16 Juniper Court")
    today = timezone.localdate()
    make_member(lots=[lot], mfa=True, since=today - 400 * DAY)
    couple = [
        services.record_person(display_name=name, email="", actor=board)
        for name in ("Morgan Lake", "Casey Lake")
    ]
    from community.models import Person

    Person.objects.unscoped("t").filter(pk__in=[p.pk for p in couple]).update(
        email="lakes@example.org"
    )
    services.transfer_lot(
        lot, new_owners=couple, transfer_date=today, actor=board, contribution=EXEMPT
    )
    sale_change.change(lot, to=today + 5 * DAY, expected=today, actor=board)
    assert MailHold.get()
    with time_machine.travel(timezone.now() + 61 * DAY, tick=True):
        assert mailhold_release.expire_old() > 0
        titles = [i.title for i in transfer_flow.forwarding_items(board)]
        assert len(titles) == 3 and not [t for t in titles if "called off" in t]
        assert sum("Morgan Lake" in t or "Casey Lake" in t for t in titles) == 2
        sale_change.note_told(lot.pk, couple[0].pk)
        assert len(transfer_flow.forwarding_items(board)) == 2
        # An older email dropped later never asks about someone who has the news.
        assert not sale_change.not_emailed(lot.pk, couple[0].pk)
    with time_machine.travel(timezone.now() + 200 * DAY, tick=True):
        assert len(transfer_flow.forwarding_items(board)) == 2  # until somebody tells them
