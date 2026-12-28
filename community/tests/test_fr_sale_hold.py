# ruff: noqa: F811
"""Review 2026-12-28 (S5): a sale recorded while the pre-launch message hold is on. The
previous owner's emailed notice is kept by the hold: the pages and the board's copy say so
(never "By email"), it is sent when mail opens although they are no owner any more, and one
that is not sent then is asked of the board on My items, with the home. Fictional data only."""

import re
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse

from comms import mailhold, mailhold_release
from comms.models import HeldMessage, HeldOutcome, HeldRelease
from comms.tests.test_mailhold_release import fresh_request, production  # noqa: F401
from community import transfer_flow
from community.tests import test_transfer_flow as tf

pytestmark = pytest.mark.django_db
w = tf.w


def _text(html) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _record(client, w, capture, **walk):
    """The sale through the pages with the hold on; (review page, finish page)."""
    assert mailhold.active()
    mail.outbox = []
    review, r = tf._walk(
        client, w, owners=[tf.BUYER_EMAIL], capture=capture, expect_done=False, **walk
    )
    return _text(review), _text(client.get(r["Location"]).content.decode())


def _open_mail(w, choice):
    with mock.patch("comms.mailhold_release._queue"):
        mailhold_release.decide(
            actor=w["board2"], request=fresh_request(w["board2"]), choice=choice
        )
    return HeldRelease.objects.get()


def _items(user) -> list[str]:
    return [i.title for i in transfer_flow.forwarding_items(user)]


def test_the_sellers_notice_held_before_launch_is_sent_when_mail_opens(
    client,
    w,
    production,
    django_capture_on_commit_callbacks,
):
    tf._consent(w["seller_person"])
    review, done = _record(client, w, django_capture_on_commit_callbacks)
    # Said before Confirm and after it; never "By email" alone.
    assert "not sent yet: the pre-launch message hold is on" in review
    assert "By email, not sent yet: the pre-launch message hold is on and keeps it" in done
    assert "A copy went to the board" in done
    assert not [m for m in mail.outbox if "transfer of your home" in m.subject]
    copy = next(m for m in mail.outbox if "Copy: notice to the previous owners" in m.subject)
    assert "by email is not sent yet: the pre-launch message hold keeps it" in copy.body
    assert "0 by email" in copy.body
    held = HeldMessage.objects.get(area=transfer_flow.NOTICE_ABOUT)
    release = _open_mail(w, "all")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        mailhold_release.run(release.pk)
    # They are a former owner now: exactly who it was written to.
    assert HeldOutcome.objects.get(held=held).outcome == "released"
    got = [m for m in mail.outbox if "transfer of your home" in m.subject]
    assert [m.to for m in got] == [[w["seller_person"].user.email]]
    assert not _items(w["board"])


def test_a_seller_who_never_chose_email_notices_still_gets_the_held_notice(
    client,
    w,
    production,
    django_capture_on_commit_callbacks,
):
    """The board ticked Email for them: the release asks no email choice of this notice."""
    tf._consent(w["seller_person"], yes=False)
    pid = w["seller_person"].pk
    _record(
        client,
        w,
        django_capture_on_commit_callbacks,
        choices={pid: {"email": True, "post": False}},
    )
    held = HeldMessage.objects.get(area=transfer_flow.NOTICE_ABOUT)
    release = _open_mail(w, "all")
    mailhold_release.run(release.pk)
    assert HeldOutcome.objects.get(held=held).outcome == "released"


@pytest.mark.parametrize("how", ["none", "expired"])
def test_a_held_notice_that_is_never_emailed_is_asked_of_the_board_with_the_home(
    client,
    w,
    production,
    django_capture_on_commit_callbacks,
    how,
):
    """Send none, or kept past 60 days: My items asks the board to mail it, once."""
    from comms.tests.test_mailhold_release import _age

    tf._consent(w["seller_person"])
    pid = w["seller_person"].pk
    _record(
        client,
        w,
        django_capture_on_commit_callbacks,
        choices={pid: {"email": True, "post": False}},
    )
    assert not _items(w["board"])
    held = HeldMessage.objects.get(area=transfer_flow.NOTICE_ABOUT)
    if how == "none":
        _open_mail(w, "none")
    else:
        _age(held.pk, 61)
        assert mailhold_release.expire_old() >= 1
    line = "Mail the notice of the transfer to 12 Juniper Court's previous owner"
    assert _items(w["board"]) == [line]
    # Not asked twice, and the page to mail it opens for the board.
    assert not transfer_flow.notice_not_emailed(w["lot"].pk, pid)
    assert _items(w["board"]) == [line]
    tf._fresh_client(client, w["board"])
    page = client.get(reverse("lot_transfer_forward", args=[w["lot"].pk, pid]))
    assert page.status_code == 200
    # Dismissed (told another way): the line goes.
    transfer_flow.dismiss_forwarding(w["lot"], w["seller_person"], actor=w["board"])
    assert not _items(w["board"])


def test_without_the_hold_the_page_says_by_email(client, w, django_capture_on_commit_callbacks):
    tf._consent(w["seller_person"])
    mail.outbox = []
    tf._walk(client, w, owners=[tf.BUYER_EMAIL], capture=django_capture_on_commit_callbacks)
    done = _text(client.get(reverse("lot_transfer_done", args=[w["lot"].pk])).content.decode())
    assert "By email." in done and "not sent yet" not in done
    assert [m for m in mail.outbox if "transfer of your home" in m.subject]
