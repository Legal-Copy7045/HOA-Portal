"""Catch-up part 41: replies to the appeal notice, an urgent text held for a
shared number, and a payment text about an account someone has left."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from arc.tests.test_paper_inbox import raw_email
from arc.tests.test_paper_inbox import w as paper_inbox  # noqa: F401 - fixture
from comms import (
    docupost,
    inbox,
    inbox_reader,
    inbox_receive,
    mailhold,
    print_mail,
    sms,
    texts,
)
from comms.models import ProviderPieceEvent
from comms.tests.fake_imap import FakeMailbox
from comms.tests.test_cr_sweep_part8 import (  # noqa: F401 - fixtures
    _sent_docupost,
    _two_letters,
    books_w,
    d,
    notice,
    postgrid_w,
)
from comms.tests.test_mailhold_release import (  # noqa: F401 - fixtures
    _consent,
    _decide_and_run,
    _outcomes,
    people,
    production,
)
from comms.tests.test_sms import fake, sms_on  # noqa: F401 - fixtures
from comms.tests.test_text_people import _all_on, _end, _noon
from comms.tests.test_text_people import people as text_people  # noqa: F401 - fixture
from community.models import ContactKind
from community.tests.factories import LotFactory, make_member
from documents import heic
from documents.validation import UploadRejected
from ledger.accounts import current_account_id

pytestmark = pytest.mark.django_db
FIXED_DAY = datetime.date(2026, 6, 28)  # as test_text_people


def test_a_reply_to_the_appeal_notice_belongs_to_the_request():
    assert inbox.thread_of_about("arc_appeal:12") == inbox.Thread("arc", 12)


def test_an_urgent_text_to_a_shared_number_goes_while_one_owner_still_gets_them(production, people):
    on = {"sms_number": "+12155550123", "sms_opt_in": True, "sms_verified_at": timezone.now()}
    _consent(people["owner"], **on)
    _consent(people["other"], **on)
    body = f"{settings.SITE_NAME} urgent: water off."
    mailhold.wrap_sms(sms.SmsProvider()).send("+12155550123", body)
    held_for = mailhold_person("+12155550123")
    for who in ("owner", "other"):
        if people[who].person.pk == held_for:
            type(people[who]).objects.filter(pk=people[who].pk).update(is_active=False)
    ok = sms.SendResult(ok=True)
    with mock.patch.object(sms.SmsProvider, "send", return_value=ok) as send:
        _decide_and_run(people["board"], "all")
    assert send.call_count == 1
    assert list(_outcomes().values()) == [("released", "urgent")]


def mailhold_person(number):
    from comms.mailhold_release import _person_for_number

    return _person_for_number(number)


@pytest.mark.usefixtures("fixed_day", "sms_on")
def test_a_payment_text_stops_when_they_left_that_account(text_people, fake):
    """Someone who still pays for another home hears nothing of this one."""
    member = text_people["household"]
    other = LotFactory()
    make_member(lots=[other])
    account = text_people["account"]
    _all_on(text_people, "household", "owner")
    ids = [member.pk, text_people["owner"].pk]
    assert texts.payment_event("bank_failed", user_ids=ids, key="p:1", account_id=account) == 2
    _end(text_people, "household")
    _join(member, current_account_id(other.pk))
    assert texts.send_queued(_noon()) == {"sent": 1, "failed": 0, "skipped": 1}


def _join(user, account_id):
    from community import services as community
    from community.models import Account, Person
    from core.policy import SYSTEM
    from core.scoping import system_access

    with system_access("t"):
        community.add_account_contact(
            Account.objects.get(pk=account_id),
            person=Person.objects.get(user=user),
            kind=ContactKind.AUTHORIZED,
            actor=SYSTEM,
        )


def test_slow_photos_of_many_emails_share_one_time_budget(paper_inbox, monkeypatch):
    """What does not fit in this check of the mailbox waits for the next, whole."""
    clock = {"now": 0.0}
    monkeypatch.setattr(inbox_receive.time, "monotonic", lambda: clock["now"])

    def slow(upload, **options):
        if heic.sniff(upload.read(16)) == "heic":
            clock["now"] += inbox_receive.CONVERT_SECONDS
        raise UploadRejected("no")

    monkeypatch.setattr("documents.validation.take_upload", slow)
    photo = [("one.heic", "image/heic", b"\x00\x00\x00\x18ftypheic" + bytes(40))]
    box = FakeMailbox()
    for files in (photo, (), photo, ()):
        box.deliver(raw_email(files=files))
    first = inbox_reader.poll(factory=box.factory())
    assert (first["state"], first["imported"], first["read"]) == ("ok", 2, 2)
    assert inbox_reader.poll(factory=box.factory())["imported"] == 2


@pytest.mark.parametrize("looked_up", [True, False])
def test_a_mailing_marked_by_looking_a_letter_up_says_confirmed(d, client, looked_up):
    """The day is when a person confirmed it, not when the letters went (#615)."""
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        _sent_docupost(d, mailing)
        d["dp"].accept_all()
        if looked_up:
            odd = next(iter(d["dp"].letters.values()))
            error = {"code": docupost.UNCERTAIN, "message": "x"}
            odd.update({"status": "failed", "cost": None, "error": error})
            odd.pop("delivery", None)
        print_mail.poll()
        if looked_up:
            piece = ProviderPieceEvent.objects.unscoped("t").get(field="error").piece
            print_mail.mark_checked(piece, actor=d["board"])
        client.force_login(d["board"])
        page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert ("Confirmed mailed" in page) is looked_up
    assert ("Marked as mailed" in page) is not looked_up


def test_a_household_member_who_paid_hears_of_it_after_the_sale(text_people):
    """SIR-4798: as their email does; one who left before it doesn't."""
    from community.models import Account, AccountContact
    from core.scoping import system_access

    member, account = text_people["household"], text_people["account"]
    today = timezone.localdate()
    with system_access("t"):
        Account.objects.filter(pk=account).update(closed_on=today)
        rows = AccountContact.objects.filter(account_id=account, person__user=member)
        rows.update(start_date=today - datetime.timedelta(days=30), end_date=today)
        assert texts._on_account(member.pk, account)
        rows.update(end_date=today - datetime.timedelta(days=1))
        assert not texts._on_account(member.pk, account)


def test_a_board_members_reply_to_the_appeal_notice_waits_for_them(monkeypatch):
    """SIR-4795: it is never put on the owner's thread by itself."""
    from types import SimpleNamespace

    from comms import inbox_match
    from comms.models import InboxHold

    monkeypatch.setattr(inbox_match, "own_staff_address", lambda *a: True)
    monkeypatch.setattr(inbox_match, "recent_landed", lambda *a: 0)
    parsed = SimpleNamespace(sender_address="a@example.com", auth=SimpleNamespace(checked=True))
    for about, held in (("arc_appeal:12", True), ("arc_decision:3", False)):
        out = inbox_match.Match(outgoing=SimpleNamespace(about=about))
        got = inbox_match._staff_match(parsed, None, (SimpleNamespace(state=""), "user"), out)
        assert (got.hold == InboxHold.STAFF_CONFIRM) is held
        assert bool(got.staff_reply) is not held
    # And the page says so, not that too many came.
    from comms import inbox_receive
    from comms.inbox_staff_reply import REASON_WORDS

    monkeypatch.setattr(inbox_receive.inbox, "known_addresses", lambda p: {"a@example.com"})
    for about, why in (("arc_appeal:12", "appeal_notice"), ("arc_decision:3", "rate_limit")):
        email = SimpleNamespace(
            auth="checked", sender_address="a@example.com", outgoing=SimpleNamespace(about=about)
        )
        assert inbox_receive.staff_hold_reason(email, object()) == why
        assert why in REASON_WORDS
