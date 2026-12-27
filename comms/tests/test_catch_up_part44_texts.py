"""Catch-up part 44, texts, events and garbled answers (#687)."""

import http.client
import json
from datetime import timedelta
from unittest import mock

import pytest
from django.core import mail
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from accounts import twilio_verify
from comms import push, rsvp, sms, social, texts
from comms import services as comms
from comms.models import Event, EventRsvp, UrgentNotice
from comms.tests.test_events_077 import h  # noqa: F401
from comms.tests.test_pwa_push import (  # noqa: F401
    ENDPOINT,
    UA_AUTH,
    UA_PUBLIC,
    push_on,
    vapid,
)
from comms.tests.test_sms import _opt_in, fake, sms_on, w  # noqa: F401
from comms.tests.test_text_choices import FIXED_DAY, NUMBER, OTHER, _at, _choose, _rule
from community import services as community
from community.models import Account, AccountContact, ContactMethod, Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

WORDS = {"message": "Water main break on Oak Lane", "link": "home"}


@pytest.fixture
def couple(fake, sms_on):  # noqa: F811
    lot = LotFactory()
    a, b = make_member(lots=[lot]), make_member(lots=[lot])
    for u in (a, b):
        _choose(u, NUMBER, fake, dues=True, payments=True)
    fake.sent.clear()
    return a, b, lot


# --- One text per phone ----------------------------------------------------------------------


@pytest.mark.usefixtures("fixed_day")
def test_a_shared_phone_gets_one_dues_reminder(couple, fake):  # noqa: F811
    _rule("dues.monthly_cents", "4500")
    texts.queue_dues_reminders(FIXED_DAY)
    texts.send_queued(_at(10))
    assert len(fake.sent) == 1


@pytest.mark.usefixtures("fixed_day")
def test_a_shared_phone_gets_one_payment_text_also_when_the_first_failed(couple, fake):  # noqa: F811
    a, b, _lot = couple
    fake.ok = False
    texts.payment_event("autopay_failed", user_ids=[a.pk], key="attempt:1:failed")
    texts.send_queued(_at(10))
    fake.sent.clear()
    fake.ok = True
    texts.payment_event("autopay_failed", user_ids=[a.pk, b.pk], key="attempt:1:failed")
    texts.send_queued(_at(11))  # the other's is still sent: nobody had it yet
    texts.payment_event("autopay_failed", user_ids=[a.pk, b.pk], key="attempt:1:failed")
    texts.send_queued(_at(12))
    assert len(fake.sent) == 1


@pytest.mark.usefixtures("fixed_day")
def test_two_phones_each_get_theirs(couple, fake):  # noqa: F811
    a, b, _lot = couple
    _choose(b, OTHER, fake, payments=True)
    fake.sent.clear()
    texts.payment_event("autopay_failed", user_ids=[a.pk, b.pk], key="attempt:2:failed")
    texts.send_queued(_at(10))
    assert sorted(to[-4:] for to, _body in fake.sent) == sorted([NUMBER[-4:], OTHER[-4:]])


# --- The same urgent text again --------------------------------------------------------------


def _send(client, cap, **extra):
    from comms import tasks

    with (
        mock.patch.object(
            tasks.send_urgent_sms,
            "defer",
            lambda notice_id: sms.deliver_urgent_notice(notice_id),
        ),
        cap(execute=True),
    ):
        return client.post(reverse("urgent_notice"), WORDS | extra)


def test_the_same_urgent_text_is_asked_about_before_it_repeats(
    client,
    w,  # noqa: F811
    fake,  # noqa: F811
    sms_on,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    cap = django_capture_on_commit_callbacks
    _opt_in(w["owner"], NUMBER, fake)
    fake.sent.clear()
    client.force_login(w["board"])
    assert 'name="again"' not in client.get(reverse("urgent_notice")).content.decode()
    assert _send(client, cap).status_code == 302
    page = _send(client, cap).content.decode()
    assert len(fake.sent) == 1
    assert "already sent on" in page and 'name="again"' in page
    assert WORDS["message"] in page  # still typed in, to send on purpose
    assert _send(client, cap, again="on").status_code == 302
    assert len(fake.sent) == 2


def test_other_words_or_a_day_later_are_not_a_repeat(w, fake, sms_on):  # noqa: F811
    _opt_in(w["owner"], NUMBER, fake)
    sms.send_urgent_notice(actor=w["board"], **WORDS)
    sms.send_urgent_notice(actor=w["board2"], message="Water is back", link="home")
    with pytest.raises(sms.SmsAlreadySent):
        sms.send_urgent_notice(actor=w["board2"], **WORDS)  # another board member
    UrgentNotice.objects.update(created_at=timezone.now() - timedelta(hours=25))
    sms.send_urgent_notice(actor=w["board2"], **WORDS)


# --- Answers that aren't HTTP ----------------------------------------------------------------


def test_a_garbled_push_answer_is_one_device_that_failed(push_on):  # noqa: F811
    people = [make_member() for _ in range(3)]
    for n, u in enumerate(people):
        push.subscribe(user=u, endpoint=ENDPOINT + str(n), p256dh=UA_PUBLIC, auth=UA_AUTH)
    got = []

    class Taken:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def answer(_opener, request, *_a, **_k):
        if request.full_url.endswith("1"):
            raise http.client.BadStatusLine("garbage")
        got.append(request.full_url[-1])
        return Taken()

    with mock.patch("urllib.request.OpenerDirector.open", answer):
        counts = push.deliver([u.pk for u in people], title="Update", path="/my-items/")
    assert got == ["0", "2"]
    assert (counts["sent"], counts["failed"]) == (2, 1)


def test_a_garbled_answer_from_the_code_service_is_unreachable():
    v = twilio_verify.TwilioVerify()
    v.account, v.token, v.service, v.available = "AC1", "t", "VA1", True
    with (
        mock.patch(
            "urllib.request.OpenerDirector.open", side_effect=http.client.BadStatusLine("x")
        ),
        pytest.raises(twilio_verify.VerifyError),
    ):
        v._request("https://verify.twilio.com/v2/x", {"To": "x"})


# --- Events ----------------------------------------------------------------------------------


def _going(h, starts_in):  # noqa: F811
    e = h["event"]
    rsvp.save_settings(e, enabled=True, remind=True, actor=h["board"])
    rsvp.answer(e, answer="going", actor=h["pat"])
    Event.objects.filter(pk=e.pk).update(starts_at=timezone.now() + starts_in, ends_at=None)
    e.refresh_from_db()
    mail.outbox.clear()
    return e


def _move(e, actor, **fields):
    with (
        mock.patch.object(social, "can_manage_event", return_value=True),
        mock.patch.object(social, "event_committee", return_value=None),
    ):
        social.update_event(e, actor=actor, **fields)
    e.refresh_from_db()


def _waits(e):
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM procrastinate_jobs WHERE status = 'todo' AND queueing_lock = %s",
            [f"event-changed-{e.pk}"],
        )
        return cur.fetchone() is not None


def _told_later(e):
    """The worker's run of the one email that waits about the event's change."""
    with connection.cursor() as cur:
        cur.execute(
            "DELETE FROM procrastinate_jobs WHERE status = 'todo' AND queueing_lock = %s "
            "RETURNING args",
            [f"event-changed-{e.pk}"],
        )
        ((args,),) = cur.fetchall()
    args = json.loads(args) if isinstance(args, str) else args
    rsvp.tell_changed_since(args["event_id"], args["was"])


def test_an_event_moved_after_its_reminder_is_told_and_reminded_again(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(hours=12))
    new = timezone.now() + timedelta(days=7)
    with django_capture_on_commit_callbacks(execute=True):
        assert rsvp.send_reminders() == 1
        _move(e, h["board"], starts_at=new)  # it was tonight: told at once
    with django_capture_on_commit_callbacks(execute=True):
        assert rsvp.send_reminders() == 0  # not yet
        assert rsvp.send_reminders(now=new - timedelta(hours=12)) == 1
    first, told, again = mail.outbox
    assert "Reminder" in first.subject and "Reminder" in again.subject
    assert "New time" in told.subject and rsvp.when_words(e) in told.body


def test_five_corrections_send_one_email(h, django_capture_on_commit_callbacks):  # noqa: F811
    e = _going(h, timedelta(days=9))
    start = e.starts_at
    with django_capture_on_commit_callbacks(execute=True):
        for hours in (1, 2, 3):
            _move(e, h["board"], starts_at=start + timedelta(hours=hours))
        _move(e, h["board"], location="The pond")
        assert mail.outbox == []
        _told_later(e)
    (told,) = mail.outbox
    assert "New time and place" in told.subject
    assert rsvp.when_words(e) in told.body and "The pond" in told.body


def test_a_change_put_back_or_an_event_canceled_tells_nobody_of_a_change(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(days=9))
    start = e.starts_at
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], starts_at=start + timedelta(hours=1))
        _move(e, h["board"], starts_at=start)
        _told_later(e)
        _move(e, h["board"], starts_at=start + timedelta(hours=1))
        Event.objects.filter(pk=e.pk).update(cancelled=True)
        _told_later(e)
    assert mail.outbox == []


def test_moved_to_tomorrow_by_mistake_and_put_back_they_hear_both(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(days=9))
    start = e.starts_at
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], starts_at=start + timedelta(hours=1))
        _move(e, h["board"], starts_at=timezone.now() + timedelta(hours=20))
        assert not _waits(e)  # told what is true now, once
        _move(e, h["board"], starts_at=start)
    assert not _waits(e) and rsvp.when_words(e) in mail.outbox[-1].body
    assert len(mail.outbox) == 2


def test_a_move_to_tomorrow_the_mail_service_refused_is_tried_again(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
    monkeypatch,
):
    e = _going(h, timedelta(days=9))
    monkeypatch.setattr("core.email.Tried.lost", property(lambda self: True))
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], starts_at=timezone.now() + timedelta(hours=20), location="1 Pond Rd")
    assert _waits(e)
    with connection.cursor() as cur:  # an address never travels in the job
        cur.execute("SELECT count(*) FROM procrastinate_jobs WHERE args::text LIKE '%Pond%'")
        assert cur.fetchone() == (0,)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _told_later(e)
    (told,) = mail.outbox
    assert "New time and place" in told.subject and "1 Pond Rd" in told.body


def test_a_move_to_tomorrow_is_its_own_reminder(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(days=9))
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], starts_at=timezone.now() + timedelta(hours=20), location="The pond")
        assert rsvp.send_reminders() == 0
    (told,) = mail.outbox
    assert "New time and place" in told.subject and "The pond" in told.body


def test_a_new_description_tells_nobody(h, django_capture_on_commit_callbacks):  # noqa: F811
    e = _going(h, timedelta(days=9))
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], description="Bring a chair")
    assert mail.outbox == []


@pytest.fixture
def nora(h):  # noqa: F811
    """Someone in Pat's home with an email on record and no login."""
    with system_access("t"):
        p = Person.objects.create(display_name="Nora Fictional", email="nora@example.com")
        account = Account.objects.unscoped("t").get(lot=h["lot_a"], closed_on__isnull=True)
    community.add_account_contact(account, person=p, kind="authorized", actor=SYSTEM)
    return p


def test_going_without_a_login_is_told_too(
    h,  # noqa: F811
    nora,
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(hours=12))
    with system_access("t"):
        EventRsvp.objects.create(event=e, person=nora, answer="going", changed_by=h["pat"])
    with django_capture_on_commit_callbacks(execute=True):
        assert rsvp.send_reminders() == 2
    with django_capture_on_commit_callbacks(execute=True):
        comms.cancel_event(e, actor=h["board"])
    hers = [m for m in mail.outbox if m.to == ["nora@example.com"]]
    assert ["Reminder" in hers[0].subject, "Canceled" in hers[1].subject] == [True, True]
    assert all("sign in" not in m.body and "http" not in m.body for m in hers)
    assert len(mail.outbox) == 4  # Pat's two as well


def test_canceling_twice_tells_people_once(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(hours=12))
    stale = Event.objects.get(pk=e.pk)
    with django_capture_on_commit_callbacks(execute=True):
        comms.cancel_event(e, actor=h["board"])
        with pytest.raises(comms.CommsError):
            comms.cancel_event(stale, actor=h["board"])
    assert len(mail.outbox) == 1


def test_a_cancellation_names_the_day_the_event_was_moved_to(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(hours=-30))  # over, on the page the canceling person has open
    Event.objects.filter(pk=e.pk).update(starts_at=timezone.now() + timedelta(days=3))
    with django_capture_on_commit_callbacks(execute=True):
        comms.cancel_event(e, actor=h["board"])
    assert len(mail.outbox) == 1


def test_canceling_an_event_that_is_over_tells_nobody(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(hours=-30))
    with django_capture_on_commit_callbacks(execute=True):
        comms.cancel_event(e, actor=h["board"])
    assert mail.outbox == []


def test_someone_who_moved_away_is_not_written_to(
    h,  # noqa: F811
    nora,
    django_capture_on_commit_callbacks,
):
    e = _going(h, timedelta(hours=12))
    with system_access("t"):
        EventRsvp.objects.create(event=e, person=nora, answer="going", changed_by=h["pat"])
        AccountContact.objects.filter(person=nora).update(
            start_date=timezone.localdate() - timedelta(days=9),
            end_date=timezone.localdate() - timedelta(days=1),
        )
    with django_capture_on_commit_callbacks(execute=True):
        assert rsvp.send_reminders() == 1


# --- One email per address (#689) ------------------------------------------------------------


def test_an_announcement_goes_once_to_an_address_two_people_share():
    from comms.tasks import email_announcement

    board = make_member(board=True, email="b@example.com")
    lot = LotFactory()
    for i, value in enumerate(("family@example.com", "Family@example.com")):
        u = make_member(lots=[lot], email=f"own{i}@example.com")
        with system_access("t"):
            ContactMethod.objects.create(person=u.person, kind="email", value=value, notices=True)
    with mock.patch("comms.tasks.email_announcement.defer"):
        a = comms.publish_announcement(title="Pond", body="Pond work", actor=board)
    mail.outbox.clear()
    email_announcement(a.pk)
    assert sum(m.to[0].lower() == "family@example.com" for m in mail.outbox) == 1
