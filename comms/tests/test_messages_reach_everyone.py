"""Messages that went astray (D-REACH): an announcement the mail service
refuses for one address, an owner notice that bounces with Amazon SES or
SMTP2Go, held messages released while mail is down, and letters to
co-owners when one has left the deed."""

from __future__ import annotations

import datetime
import json
import smtplib
from collections import Counter
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import bounces, delivery, mailhold_release, owner_comms, papermail, ses
from comms.models import (
    Announcement,
    CommunicationDelivery,
    EmailBounce,
    HeldPayload,
    HeldRelease,
    Mailing,
    OutgoingEmail,
    OwnerCommunication,
)
from comms.services import publish_announcement
from comms.tests.test_bounces import send_meeting_notice
from comms.tests.test_mailhold_release import (  # noqa: F401
    _consent,
    _decide_and_run,
    _fresh_client,
    _outcomes,
    _send,
    people,
    production,
)
from comms.tests.test_ses import FakeAws, _bounce, fake  # noqa: F401
from community import services as community
from community.models import Account, ContactMethod, ContactProfile, Ownership, Person
from community.tests.factories import LotFactory, make_member
from core import features
from core.email import EmailUnavailable
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

SHARED = "reeds@example.com"


def _announcement(board):
    with mock.patch("comms.tasks.email_announcement.defer"):
        return publish_announcement(title="Pond", body="Pond work", actor=board)


def _worker(task, *args):
    """Run a task as the worker does: its own retry rule decides."""
    tries = 0
    while True:
        try:
            return task(*args), tries + 1
        except Exception as exc:
            tries += 1
            job = SimpleNamespace(attempts=tries)
            if task.get_retry_exception(exception=exc, job=job) is None:
                return None, tries


def _refusing(fake, address, times):  # noqa: F811
    """Amazon SES refuses this address so many times; counts who was taken."""
    took, left = Counter(), [times]

    def aws(method, url, data, headers, timeout):
        if url.endswith("outbound-emails"):
            to = json.loads(data)["Destination"]["ToAddresses"]
            if to == [address] and left[0]:
                left[0] -= 1
                return 429, {}, json.dumps({"message": "Maximum sending rate exceeded."}).encode()
            took.update(to)
        return fake(method, url, data, headers, timeout)

    return took, aws


# --- Announcements --------------------------------------------------------------------------


@pytest.fixture
def four_owners():
    board = make_member(board=True, email="b@example.com")
    for i in range(4):
        make_member(lots=[LotFactory()], email=f"own{i}@example.com")
    return board


def test_an_announcement_refused_once_reaches_everyone_once(fake, monkeypatch, four_owners):  # noqa: F811
    a = _announcement(four_owners)
    from comms.tasks import email_announcement

    took, aws = _refusing(fake, "own1@example.com", 1)
    monkeypatch.setattr(ses, "transport", aws)
    reached, runs = _worker(email_announcement, a.pk)
    assert (reached, runs) == (5, 2)
    assert len(took) == 5 and set(took.values()) == {1}
    assert Announcement.objects.get(pk=a.pk).emailed_count == 5


def test_an_address_always_refused_never_stops_the_others(fake, monkeypatch, four_owners):  # noqa: F811
    a = _announcement(four_owners)
    from comms.tasks import EMAIL_RETRY, email_announcement

    took, aws = _refusing(fake, "own1@example.com", 99)
    monkeypatch.setattr(ses, "transport", aws)
    reached, runs = _worker(email_announcement, a.pk)
    assert reached is None and runs == EMAIL_RETRY.max_attempts
    assert len(took) == 4 and set(took.values()) == {1}
    assert "own1@example.com" not in took
    assert Announcement.objects.get(pk=a.pk).emailed_count == 4


def test_an_owner_who_cannot_sign_in_gets_the_announcement_itself():
    from comms.tasks import email_announcement

    board = make_member(board=True, email="b@example.com")
    with system_access("test"):
        for name, consent in (("Pat Reed", True), ("Sam Mail", False)):
            person = Person.objects.create(
                display_name=name, email=f"{name.split()[0].lower()}@example.com"
            )
            community.record_ownership(
                person=person, lot=LotFactory(), start_date=datetime.date(2020, 1, 1), actor=SYSTEM
            )
            ContactProfile.objects.update_or_create(
                person=person, defaults={"electronic_notice_consent": consent}
            )
    a = _announcement(board)
    mail.outbox.clear()
    assert email_announcement(a.pk) == 2
    bodies = {m.to[0]: m.body for m in mail.outbox}
    assert set(bodies) == {"b@example.com", "pat@example.com"}
    assert "Pond work" in bodies["pat@example.com"] and "sign in" not in bodies["pat@example.com"]
    assert "Pond work" not in bodies["b@example.com"]


def test_a_board_announcement_goes_to_no_owner():
    from comms.tasks import email_announcement

    board = make_member(board=True, email="b@example.com")
    _shared(LotFactory(), True, True)
    with mock.patch("comms.tasks.email_announcement.defer"):
        a = publish_announcement(title="Pond", body="Pond work", audience="board", actor=board)
    mail.outbox.clear()
    email_announcement(a.pk)
    assert {m.to[0] for m in mail.outbox} == {"b@example.com"}


def test_an_extra_address_two_people_share_gets_one_announcement():
    board = make_member(board=True, email="b@example.com")
    lot = LotFactory()
    for i, value in enumerate(("family@example.com", "Family@example.com")):
        user = make_member(lots=[lot], email=f"own{i}@example.com")
        with system_access("test"):
            ContactMethod.objects.create(
                person=user.person, kind="email", value=value, notices=True
            )
    from comms.tasks import email_announcement

    a = _announcement(board)
    mail.outbox.clear()
    email_announcement(a.pk)
    assert sum(m.to[0].lower() == "family@example.com" for m in mail.outbox) == 1


# --- A notice that bounces ------------------------------------------------------------------


def _notice():
    from governance import services as gov

    board = make_member(board=True, email="nb@example.com")
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Town hall",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=board,
    )
    send_meeting_notice(meeting, actor=board)
    with system_access("test"):
        return OwnerCommunication.objects.latest("id")


def _on_paper(comm):
    with system_access("test"):
        return set(
            CommunicationDelivery.objects.filter(
                communication=comm, channel="paper", mailing__isnull=False
            ).values_list("person_id", flat=True)
        )


def _shared(lot, *consents):
    out = []
    with system_access("test"):
        for i, consent in enumerate(consents):
            p = Person.objects.create(display_name=f"Reed {i}", email=SHARED)
            Ownership.objects.create(person=p, lot=lot, start_date=datetime.date(2020, 1, 1))
            ContactProfile.objects.create(
                person=p, electronic_notice_consent=consent, consent_changed_at=timezone.now()
            )
            out.append(p)
    return out


def _report_bounce(fake, comm, address):  # noqa: F811
    with system_access("test"):
        out = OutgoingEmail.objects.filter(about=f"owner_comm:{comm.pk}").first()
    n = next(i for i in range(1, fake.next_id + 1) if FakeAws.mid(i) == out.provider_message_id)
    fake.report(_bounce(n, address))
    return delivery.pull()


def test_a_notice_that_bounces_with_ses_goes_on_paper_once(fake):  # noqa: F811
    owner = make_member(lots=[LotFactory(street_address="12 Bounce Lane")], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    assert _on_paper(comm) == set()
    assert _report_bounce(fake, comm, "o@example.com")["hard"] == 1
    assert _on_paper(comm) == {owner.person.pk}
    with system_access("test"):
        made = Mailing.objects.count()
    owner_comms.on_bounce(owner.person.pk, f"owner_comm:{comm.pk}")
    with system_access("test"):
        assert Mailing.objects.count() == made


def test_both_owners_of_a_bouncing_address_get_the_letter(fake):  # noqa: F811
    pat, sam = _shared(LotFactory(street_address="12 Shared Lane"), True, True)
    comm = _notice()
    _report_bounce(fake, comm, SHARED)
    assert _on_paper(comm) == {pat.pk, sam.pk}


def test_a_letter_that_fails_is_left_to_the_worker(fake):  # noqa: F811
    from comms.tasks import bounced_notice_on_paper

    owner = make_member(lots=[LotFactory(street_address="12 Bounce Lane")], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    about = f"owner_comm:{comm.pk}"
    with (
        mock.patch("comms.owner_comms.on_bounce", side_effect=RuntimeError),
        mock.patch("comms.tasks.bounced_notice_on_paper.configure") as later,
    ):
        assert _report_bounce(fake, comm, "o@example.com")["hard"] == 1
    later.return_value.defer.assert_called_once_with(person_id=owner.person.pk, about=about)
    bounced_notice_on_paper(person_id=owner.person.pk, about=about)
    assert _on_paper(comm) == {owner.person.pk}


def test_the_worker_makes_no_letter_the_board_sent_meanwhile(fake):  # noqa: F811
    from comms.tasks import bounced_notice_on_paper

    owner = make_member(lots=[LotFactory(street_address="12 Bounce Lane")], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    with (
        mock.patch("comms.owner_comms.on_bounce", side_effect=RuntimeError),
        mock.patch("comms.tasks.bounced_notice_on_paper.configure"),
    ):
        _report_bounce(fake, comm, "o@example.com")
    board = make_member(board=True, email="b2@example.com")
    lot = owner.person.ownerships.unscoped("test").get().lot
    assert bounces.mark_paper_sent(lot, actor=board) == 1
    bounced_notice_on_paper(person_id=owner.person.pk, about=f"owner_comm:{comm.pk}")
    assert _on_paper(comm) == set()


def test_a_letter_about_something_else_is_not_the_paper_copy(fake):  # noqa: F811
    """The home got another letter, or its co-owner's, before the worker tried again."""
    from comms.tasks import bounced_notice_on_paper

    lot = LotFactory(street_address="12 Bounce Lane")
    owner = make_member(lots=[lot], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    _bounced(owner.person, "old@example.com")
    comm = _notice()
    with (
        mock.patch("comms.owner_comms.on_bounce", side_effect=RuntimeError),
        mock.patch("comms.tasks.bounced_notice_on_paper.configure"),
    ):
        _report_bounce(fake, comm, "o@example.com")
    papermail.create_mailing(
        actor=make_member(board=True, email="b2@example.com"),
        defaults=papermail.source_defaults(),
        subject="Leaves",
        body="B",
        everyone=True,
        lot_id=lot.pk,
    )
    bounced_notice_on_paper(person_id=owner.person.pk, about=f"owner_comm:{comm.pk}")
    assert _on_paper(comm) == {owner.person.pk}


def _bounced(person, address):
    with system_access("test"):
        EmailBounce.objects.create(
            person=person,
            address_hash=bounces.address_hash(address),
            kind="hard",
            mail_kind="notice",
            status="5.1.1",
            sent_at=timezone.now(),
            received_at=timezone.now(),
            dedupe=address,
        )


def test_the_next_notice_to_a_bouncing_address_goes_on_paper():
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    owner = make_member(lots=[LotFactory(street_address="12 Bounce Lane")], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    _bounced(owner.person, "o@example.com")
    row = next(r for r in community.owner_notice_plan() if r["person_id"] == owner.person.pk)
    assert (row["channel"], row["reason"], row["emails"]) == ("paper", "bounced", [])
    assert community.owner_notice_recipients() == ([], [owner.person])
    assert _on_paper(_notice()) == {owner.person.pk}


def test_an_extra_address_that_works_still_gets_the_notice():
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    owner = make_member(lots=[LotFactory()], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    with system_access("test"):
        ContactMethod.objects.create(
            person=owner.person, kind="email", value="work@example.com", notices=True
        )
    _bounced(owner.person, "o@example.com")
    assert community.notice_addresses(owner.person.pk) == ["work@example.com"]
    assert community.paper_mail_groups() == []


def test_a_cleared_address_gets_notices_by_email_again():
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    board = make_member(board=True, email="b@example.com")
    owner = make_member(lots=[LotFactory()], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    _bounced(owner.person, "o@example.com")
    assert community.notice_addresses(owner.person.pk) == []
    bounces.clear(owner.person, actor=board)
    assert community.notice_addresses(owner.person.pk) == ["o@example.com"]


# --- Held messages released while mail is down ------------------------------------------------


def _down(*addresses, exc=OSError):
    """The mail server refuses these addresses (none named: every one)."""
    from django.core.mail.backends.locmem import EmailBackend

    real = EmailBackend.send_messages

    def send(self, messages):
        for m in messages:
            if not addresses or set(m.recipients()) & set(addresses):
                raise exc() if isinstance(exc, type) else exc
        return real(self, messages)

    return mock.patch.object(EmailBackend, "send_messages", send)


def _again():
    with mock.patch("comms.notify.mail_board") as told:
        mailhold_release.run(HeldRelease.objects.get().pk)
    return told


def test_an_email_the_service_did_not_take_is_kept_and_sent_later(production, people):  # noqa: F811
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    with _down("owner.a@example.com"):
        release, told = _decide_and_run(people["board"])
    assert [m.to for m in mail.outbox] == [["owner.b@example.com"]]
    assert [o for o, _r in _outcomes().values()] == ["released"]
    assert HeldPayload.objects.unscoped("test").count() == 1
    assert not told.called  # not finished: nothing is said to be done yet
    assert not mailhold_release.progress(release)["finished"]
    assert _again().called
    assert [m.to for m in mail.outbox] == [["owner.b@example.com"], ["owner.a@example.com"]]
    assert {o for o, _r in _outcomes().values()} == {"released"}
    assert HeldPayload.objects.unscoped("test").count() == 0


def test_a_pass_stops_trying_while_mail_is_down(production, people):  # noqa: F811
    for _ in range(6):
        _send("owner.a@example.com")
    with (
        _down(),
        mock.patch(
            "comms.mailhold_release._send_email", wraps=mailhold_release._send_email
        ) as tried,
    ):
        _decide_and_run(people["board"])
    assert tried.call_count == mailhold_release.STOP_AFTER
    assert _outcomes() == {}
    _again()
    assert len(_outcomes()) == 6


def test_an_address_refused_for_good_is_not_tried_again(production, people):  # noqa: F811
    _send("owner.a@example.com")
    refused = smtplib.SMTPRecipientsRefused({"owner.a@example.com": (550, b"no such user")})
    with _down(exc=refused):
        _decide_and_run(people["board"])
    assert list(_outcomes().values()) == [("skipped", "not_sent")]


def test_it_gives_up_after_six_days(production, people):  # noqa: F811
    _send("owner.a@example.com")
    with _down():
        _decide_and_run(people["board"])
        assert _outcomes() == {}
        with mock.patch.object(mailhold_release, "GIVE_UP", datetime.timedelta(seconds=-1)):
            _again()
    assert list(_outcomes().values()) == [("skipped", "not_sent")]


def test_a_few_refused_never_stand_in_front_of_the_rest(production, people):  # noqa: F811
    for _ in range(3):
        _send("owner.a@example.com")
    _send("owner.b@example.com")
    with _down("owner.a@example.com"):
        _decide_and_run(people["board"])
        assert _outcomes() == {}
        real, now = timezone.now, timezone.now()
        for n in range(1, 5):
            later = now + n * mailhold_release.RESUME_AFTER + datetime.timedelta(minutes=1)
            with mock.patch("comms.mailhold_release.timezone.now", lambda at=later: at):
                _again()
        assert timezone.now is real
    assert [m.to for m in mail.outbox] == [["owner.b@example.com"]]


def test_tried_every_ten_minutes_then_hourly(production, people):  # noqa: F811
    _send("owner.a@example.com")
    with _down():
        release, _told = _decide_and_run(people["board"])
    day = release.decided_at.replace(minute=0, second=0, microsecond=0)
    with mock.patch("comms.mailhold_release._queue") as queued:
        assert mailhold_release.resume_stalled(release.decided_at) == 0
        soon = release.decided_at + datetime.timedelta(minutes=11)
        assert mailhold_release.resume_stalled(soon) == 1
        assert mailhold_release.resume_stalled(day + datetime.timedelta(days=2)) == 1
        half_past = day + datetime.timedelta(days=2, minutes=30)
        assert mailhold_release.resume_stalled(half_past) == 0
    assert queued.call_count == 2


def test_the_page_says_what_still_waits(client, production, people):  # noqa: F811
    _send("owner.a@example.com")
    with _down():
        release, _told = _decide_and_run(people["board"])
    _fresh_client(client, people["board"])
    url = reverse("mail_hold_release_status")
    assert "held-release-waiting" not in client.get(url).content.decode()
    later = release.decided_at + datetime.timedelta(minutes=20)
    with mock.patch("comms.mailhold_release.timezone.now", lambda: later):
        assert "1 not sent yet" in client.get(url).content.decode()


@pytest.mark.parametrize("why", ["bouncing", "no_consent", "address_changed", "not_sent"])
def test_a_held_notice_that_is_not_emailed_goes_on_paper(production, people, why):  # noqa: F811
    owner = people["owner"]
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    down = mock.MagicMock()
    if why == "bouncing":
        _bounced(owner.person, owner.email)
    elif why == "no_consent":
        _consent(owner, electronic_notice_consent=False)
    elif why == "address_changed":
        type(owner).objects.filter(pk=owner.pk).update(email="new@example.com")
    else:
        down = _down(exc=smtplib.SMTPDataError(554, b"refused"))
    with down:
        _decide_and_run(people["board"])
    assert ("skipped", why) in _outcomes().values()
    assert owner.person.pk in _on_paper(comm)


def test_a_paper_copy_that_fails_keeps_the_held_notice(production, people):  # noqa: F811
    owner = people["owner"]
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    _consent(owner, electronic_notice_consent=False)
    with mock.patch("comms.owner_comms.paper_instead", side_effect=RuntimeError):
        _decide_and_run(people["board"])
    assert _outcomes() == {}
    _again()
    assert owner.person.pk in _on_paper(comm)


def test_the_hold_switched_on_again_makes_no_letters(production, people):  # noqa: F811
    from comms.models import MailHold
    from comms.tests.test_mailhold_release import _decide

    owner = people["owner"]
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    before = _on_paper(comm)  # the owners who take paper
    release, _queued = _decide(people["board"], "all")
    MailHold.objects.update(on=True, since=timezone.now())
    from core import request_cache

    request_cache.forget("mailhold.")
    mailhold_release.run(release.pk)
    assert ("skipped", "hold_on") in _outcomes().values()
    assert _on_paper(comm) == before and owner.person.pk not in before


def test_a_held_notice_is_judged_by_whom_it_was_for(production, people):  # noqa: F811
    """Two owners share an address; the notice was for the one on email."""
    _shared(LotFactory(), False, True)
    _notice()
    _decide_and_run(people["board"])
    assert [m.to for m in mail.outbox].count([SHARED]) == 1


def test_a_co_owner_back_on_paper_gets_the_held_notice_there(production, people):  # noqa: F811
    """The notice still goes to the address for the other owner."""
    pat, sam = _shared(LotFactory(), True, True)
    comm = _notice()
    with system_access("test"):
        ContactProfile.objects.filter(person=pat).update(electronic_notice_consent=False)
    _decide_and_run(people["board"])
    assert [SHARED] in [m.to for m in mail.outbox]
    assert pat.pk in _on_paper(comm) and sam.pk not in _on_paper(comm)


@pytest.mark.parametrize("kind", ["statement", "notice", "account"])
def test_held_personal_mail_never_goes_to_the_addresss_next_holder(production, people, kind):  # noqa: F811
    """The address was entered for the wrong owner and corrected during the hold."""
    owner, other = people["owner"], people["other"]
    _send(owner.email, kind=kind, about=("statement", 1))
    with system_access("test"):
        owner.person.email = "new@example.com"
        owner.person.save()
        ContactMethod.objects.create(
            person=other.person, kind="email", value=owner.email, notices=True
        )
        Person.objects.filter(user=owner).update(user=None)
    for user in (owner, other):
        _consent(user, electronic_notice_consent=True)
    _decide_and_run(people["board"])
    assert mail.outbox == []
    assert list(_outcomes().values()) == [("skipped", "address_changed")]


@pytest.mark.parametrize("why", ["new_address", "own_address_too"])
def test_everyone_the_held_notice_was_for_gets_it(production, people, why):  # noqa: F811
    """Two shared an address; one has a new one since, or withdrew with one of their own."""
    pat, sam = _shared(LotFactory(), True, True)
    with system_access("test"):
        if why == "own_address_too":
            ContactMethod.objects.create(
                person=pat, kind="email", value="pat.own@example.com", notices=True
            )
    comm = _notice()
    with system_access("test"):
        if why == "new_address":
            pat.email = "pat.new@example.com"
            pat.save()
        else:
            ContactProfile.objects.filter(person=pat).update(electronic_notice_consent=False)
    _decide_and_run(people["board"])
    assert [SHARED] in [m.to for m in mail.outbox]
    assert pat.pk in _on_paper(comm) and sam.pk not in _on_paper(comm)


@pytest.mark.parametrize("consent", [True, False])
def test_a_pre_launch_send_writes_no_email_to_a_bouncing_address(consent):
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    owner = make_member(lots=[LotFactory()], email="o@example.com")
    _consent(owner, electronic_notice_consent=consent)
    [row] = owner_comms.prelaunch_plan()
    assert row["emails"] == ["o@example.com"]
    _bounced(owner.person, "o@example.com")
    [row] = owner_comms.prelaunch_plan()
    assert (row["channel"], row["emails"]) == ("paper", [])


@pytest.mark.parametrize("first", [True, False])
def test_a_held_notice_that_went_to_another_address_makes_no_letter(production, people, first):  # noqa: F811
    owner = people["owner"]
    _consent(owner, electronic_notice_consent=True)
    with system_access("test"):
        extra = ContactMethod.objects.create(
            person=owner.person, kind="email", value="extra@example.com", notices=True
        )
    comm = _notice()
    with system_access("test"):
        extra.delete()
    order = mailhold_release._still_to_send
    with mock.patch.object(
        mailhold_release, "_still_to_send", lambda r: order(r) if first else order(r)[::-1]
    ):
        _decide_and_run(people["board"])
    assert [owner.email] in [m.to for m in mail.outbox]
    assert ["extra@example.com"] not in [m.to for m in mail.outbox]
    assert owner.person.pk not in _on_paper(comm)


def test_hourly_passes_start_at_every_message():
    release = SimpleNamespace(
        chosen_ids=[1, 2, 3, 4, 5, 6], decided_at=timezone.now() - datetime.timedelta(days=2)
    )
    first = set()
    for hours in range(6):
        now = timezone.now() + datetime.timedelta(hours=hours)
        with mock.patch("comms.mailhold_release.timezone.now", lambda now=now: now):
            first.add(mailhold_release._still_to_send(release)[0])
    assert first == {1, 2, 3, 4, 5, 6}


def test_a_release_already_waiting_in_the_queue_stops_nothing(production, people):  # noqa: F811
    from procrastinate.exceptions import AlreadyEnqueued

    _send("owner.a@example.com")
    with _down():
        release, _told = _decide_and_run(people["board"])
    later = release.decided_at + datetime.timedelta(minutes=20)
    with mock.patch("comms.tasks.release_held_mail.configure") as configure:
        configure.return_value.defer.side_effect = AlreadyEnqueued
        assert mailhold_release.resume_stalled(later) == 1
    configure.assert_called_once_with(queueing_lock=f"release_held_mail:{release.pk}")


# --- Statements ------------------------------------------------------------------------------


@pytest.mark.parametrize("on", [True, False])
def test_statements_go_on_paper_while_an_owners_email_bounces(on):
    from ledger import notice_email, statement_email

    features.set_feature(bounces.FEATURE, on, actor=SYSTEM)
    lot = LotFactory(street_address="12 Bounce Lane")
    owner = make_member(lots=[lot], email="o@example.com")
    _consent(owner, electronic_notice_consent=True)
    _bounced(owner.person, "o@example.com")
    with system_access("test"):
        account = Account.objects.get(lot=lot)

    def how():
        return (
            [p for g in community.paper_statement_groups() for p in g["people"]],
            [r.email for r in statement_email.recipients(account)],
            community.statement_emailed_lots([lot.pk]),
            notice_email.recipients(lot.pk, working=True),
            notice_email.recipients_by_lot(),
        )

    paper = ([owner.person.pk], [], set(), [], {})
    email = ([], ["o@example.com"], {lot.pk}, ["o@example.com"], {lot.pk: ["o@example.com"]})
    assert how() == (paper if on else email)
    if on:
        bounces.clear(owner.person, actor=make_member(board=True, email="b2@example.com"))
        assert how() == email


# --- Letters to co-owners --------------------------------------------------------------------


@pytest.fixture
def two_owners():
    lot = LotFactory(street_address="7 Lakeview Lane\nAnytown, PA 19380")
    pat = make_member(lots=[lot], email="pat@example.com").person
    sam = make_member(lots=[lot], email="sam@example.com").person
    board = make_member(board=True, email="b@example.com")
    m = papermail.create_mailing(
        actor=board,
        defaults=papermail.source_defaults(),
        subject="S",
        body="B",
        everyone=True,
        lot_id=lot.pk,
    )
    return SimpleNamespace(lot=lot, pat=pat, sam=sam, board=board, mailing=m)


def _leave(w, person):
    with system_access("test"):
        o = Ownership.objects.get(person=person, lot=w.lot)
    community.end_ownership(o, actor=w.board)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={
                "mail_to_home": False,
                "mail_street": "99 Elsewhere Road",
                "mail_city": "Farville",
                "mail_state": "NJ",
                "mail_zip": "08000",
            },
        )


@pytest.mark.parametrize("who", ["pat", "sam"])
def test_a_letter_goes_to_the_co_owner_still_on_the_deed(two_owners, who):
    w = two_owners
    gone, stays = (w.pat, w.sam) if who == "pat" else (w.sam, w.pat)
    assert len(papermail.letters(w.mailing)[0]["names"]) == 2
    _leave(w, gone)
    [letter] = papermail.letters(w.mailing)
    assert letter["names"] == [stays.display_name]
    assert "Elsewhere" not in letter["address"] and "Lakeview" in letter["address"]


def test_a_letter_already_mailed_keeps_its_names(two_owners):
    """Also when the change recorded later is dated before the mailing."""
    w = two_owners
    papermail.record_mailed(w.mailing, actor=w.board, mailed_on=timezone.localdate())
    _leave(w, w.pat)
    [letter] = papermail.letters(w.mailing)
    assert len(letter["names"]) == 2


@pytest.mark.parametrize("how", ["recorded_late", "by_service"])
def test_a_letter_keeps_the_names_it_was_made_with(two_owners, how):
    """Marked mailed days later, or once the service has taken it: the co-owner
    left after it was made."""
    from comms.models import MailingEvent, ProviderMailing

    w, now = two_owners, timezone.now()
    if how == "by_service":
        with system_access("test"):
            ProviderMailing.objects.create(mailing=w.mailing, sent_by=w.board)
    _leave(w, w.pat)
    with system_access("test"):
        MailingEvent.objects.create(
            mailing=w.mailing,
            kind="mailed",
            mailed_on=timezone.localdate(now - datetime.timedelta(days=how == "recorded_late")),
            recorded_by=w.board,
            recorded_at=now + datetime.timedelta(minutes=5),
        )
    [letter] = papermail.letters(w.mailing)
    assert len(letter["names"]) == 2


@pytest.mark.parametrize("refused_by_service", [False, True])
def test_a_letter_mailed_after_one_left_names_the_other(two_owners, refused_by_service):
    w = two_owners
    if refused_by_service:  # handed over first, and it mailed none
        from comms.models import ProviderMailing, ProviderSettlement

        with system_access("test"):
            handed = ProviderMailing.objects.create(mailing=w.mailing, sent_by=w.board)
            ProviderSettlement.objects.create(provider_mailing=handed, failed_pieces=1)
    _leave(w, w.pat)
    papermail.record_mailed(w.mailing, actor=w.board, mailed_on=timezone.localdate())
    [letter] = papermail.letters(w.mailing)
    assert letter["names"] == [w.sam.display_name]


def test_a_letter_when_everyone_has_left_is_as_before(two_owners):
    w = two_owners
    for person in (w.pat, w.sam):
        _leave(w, person)
    [letter] = papermail.letters(w.mailing)
    assert len(letter["names"]) == 2


def test_the_mail_error_is_the_one_the_worker_retries():
    from comms.tasks import EMAIL_RETRY

    assert EmailUnavailable in EMAIL_RETRY.retry_exceptions
