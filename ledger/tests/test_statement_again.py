"""A month's statement that did not arrive (D-REACH): what the mail service
refused is sent again for six days, and what bounced goes on paper."""

from __future__ import annotations

import datetime
import smtplib
from unittest import mock

import pytest
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.db import OperationalError
from django.utils import timezone

from comms import bounces
from comms.models import EmailSendFailure, Mailing, MailingEvent, OutgoingEmail
from comms.ses import SesError
from community import services as community
from community.models import (
    Account,
    AccountContact,
    ContactKind,
    ContactProfile,
    Person,
)
from community.tests.factories import LotFactory, days_ago, make_member
from core import failed_work
from core.models import FailedWork
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import statement_again, statement_email, statement_send
from ledger.models import StatementEmail
from ledger.models_statement_send import StatementSend

pytestmark = pytest.mark.django_db

CASEY, MORGAN = "casey@example.com", "morgan@example.com"


@pytest.fixture(autouse=True)
def real_backend(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""


@pytest.fixture
def signed_up():
    """Who has finished signing up (user ids)."""
    ids = set()
    with mock.patch("payments.pay_codes.signed_up", lambda asked: ids & set(asked)):
        yield ids


class Refusing(set):
    error: Exception = OSError("down")


@pytest.fixture
def refuse():
    """The addresses the mail service refuses now, or "all"."""
    bad = Refusing()
    real = EmailBackend.send_messages

    def send(self, messages):
        if "all" in bad or any(set(m.recipients()) & bad for m in messages):
            raise bad.error
        return real(self, messages)

    with mock.patch.object(EmailBackend, "send_messages", send):
        yield bad


def _choose_email(person, consent=True):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={
                "electronic_notice_consent": consent,
                "consent_changed_at": timezone.now() - datetime.timedelta(days=30),
            },
        )


def _home(n=7):
    return LotFactory(street_address=f"{n} Lakeview Lane\nAnytown, PA 19380")


def _signs_in(lot, email, signed_up):
    user = make_member(email=email, lots=[lot])
    signed_up.add(user.pk)
    _choose_email(user.person)
    return user.person


def _no_login(lot, name, email="", consent=True):
    with system_access("test"):
        p = Person.objects.create(display_name=name, email=email)
    community.record_ownership(person=p, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    _choose_email(p, consent)
    return p


def _household(lot):
    with system_access("test"):
        kit = Person.objects.create(display_name="Kit Helper", email="kit@example.com")
        AccountContact.objects.create(
            account=Account.objects.get(lot=lot),
            person=kit,
            kind=ContactKind.VIEW_ONLY,
            start_date=days_ago(9),
        )
    _choose_email(kit)


def _month(capture):
    day = timezone.localdate()
    with capture(execute=True):
        statement_email.send_monthly_statements(year=day.year, month=day.month)


def _to():
    return sorted(a for m in mail.outbox for a in m.to)


def _batch(lot, casey):
    with system_access("test"):
        return Mailing.objects.create(
            kind="statement",
            subject="Statement",
            body="x",
            audience="post",
            statement_period="2026-01",
            groups=[{"lot": lot.pk, "people": [casey.pk], "names": ["C"], "address": "x"}],
            homes_count=1,
            letters_count=1,
            letter_date=timezone.localdate(),
        )


def _letters():
    with system_access("test"):
        return [sorted(g["people"]) for m in Mailing.objects.order_by("pk") for g in m.groups]


def _bounce(address, capture, *, kind="hard", dedupe="b1"):
    """The delivery report of the statement last sent to this address."""
    with system_access("test"):
        about = (
            OutgoingEmail.objects.filter(address_hash=bounces.address_hash(address))
            .order_by("-sent_at")
            .first()
            .about
        )
    parsed = mock.Mock(
        check_recipients=False,
        ref="",
        address_hash=bounces.address_hash(address),
        kind=kind,
        mail_kind="statement",
        about=about,
        status="5.1.1",
        sent_at=timezone.now(),
        dedupe=dedupe,
    )
    with (
        mock.patch.object(bounces, "_match", lambda p, known: (None, p.address_hash)),
        capture(execute=True),
    ):
        return bounces.record([parsed])


# --- The mail service was down ------------------------------------------------------------


def test_a_month_refused_while_mail_was_down_is_sent_when_it_is_back(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    _signs_in(_home(), CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    assert statement_again.run() == 0 and mail.outbox == []
    assert not FailedWork.objects.exists()  # still being tried
    refuse.clear()
    assert statement_again.run() == 1
    assert _to() == [CASEY] and mail.outbox[0].attachments
    assert statement_again.run() == 0 and _to() == [CASEY]
    assert _letters() == []


def test_only_the_person_it_was_refused_for_gets_it_again(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    lot = _home()
    _signs_in(lot, CASEY, signed_up)
    _signs_in(lot, MORGAN, signed_up)
    refuse.add(CASEY)
    _month(django_capture_on_commit_callbacks)
    assert _to() == [MORGAN]
    refuse.clear()
    statement_again.run()
    assert _to() == [CASEY, MORGAN]


def test_an_owner_with_a_letter_gets_no_email_as_well_but_their_household_does(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    lot = _home()
    casey = _no_login(lot, "Casey Madeup", CASEY)
    _household(lot)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    assert _letters() == [[casey.pk]]
    refuse.clear()
    statement_again.run()
    assert _to() == ["kit@example.com"] and _letters() == [[casey.pk]]


def test_a_month_sent_before_this_kept_records_is_never_sent_twice(signed_up):
    lot = _home()
    _signs_in(lot, CASEY, signed_up)
    day = timezone.localdate()
    with system_access("test"):
        StatementEmail.objects.create(
            account=Account.objects.get(lot=lot), period=f"{day:%Y-%m}", recipients=1
        )
    assert statement_again.run() == 0 and mail.outbox == []


def test_nobody_who_left_or_went_over_to_mail_gets_it_again(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    sold, paper = _home(7), _home(8)
    _signs_in(sold, CASEY, signed_up)
    morgan = _signs_in(paper, MORGAN, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    with system_access("test"):
        buyer = Person.objects.create(display_name="Quinn Buyer", email="quinn@example.com")
    community.transfer_lot(
        sold, new_owners=[buyer], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    _choose_email(buyer)
    _choose_email(morgan, consent=False)
    mail.outbox.clear()
    assert statement_again.run() == 0 and mail.outbox == []


def test_a_home_in_bankruptcy_is_left_alone(signed_up, refuse, django_capture_on_commit_callbacks):
    from ledger.models_auto import HoldReason

    lot = _home()
    _signs_in(lot, CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    held = {lot.pk: mock.Mock(reason=HoldReason.BANKRUPTCY)}
    with mock.patch("ledger.collection_holds.in_force_map", lambda: held):
        assert statement_again.run() == 0 and mail.outbox == []


def test_a_mail_service_that_is_down_is_asked_for_three_homes_only(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    for n in range(5):
        _signs_in(_home(n + 1), f"owner{n}@example.com", signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    with system_access("test"):
        before = EmailSendFailure.objects.count()
        statement_again.run()
        assert EmailSendFailure.objects.count() == before + 3
    refuse.clear()
    assert statement_again.run() == 5


def test_the_board_is_told_once_after_six_days(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    _signs_in(_home(7), CASEY, signed_up)
    _signs_in(_home(8), MORGAN, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    later = timezone.now() + datetime.timedelta(days=6, hours=1)
    statement_again.run(later)
    statement_again.run(later + datetime.timedelta(hours=3))
    row = FailedWork.objects.get()
    assert (row.name, row.state, row.count) == ("statements_refused", FailedWork.State.OPEN, 2)
    assert failed_work.title(row) == "The month's statement email reached nobody in 2 homes"
    FailedWork.objects.update(told_at=later)
    again = failed_work.report("statements_refused", row.key.partition(":")[2], 1)
    assert (again.count, again.told_at) == (3, None)  # the added home is told too
    work = failed_work.work_of(row)
    assert work.urgent and "Sends" in work.do and not failed_work.can_run(row)
    failed_work.collect_checks(timezone.now())  # no health check ends it: a person does
    assert FailedWork.objects.get().state == FailedWork.State.OPEN
    assert mail.outbox == []


@pytest.mark.parametrize("answer", ["smtp", "ses"])
def test_a_refused_address_is_told_at_once_and_not_tried_again(
    signed_up, refuse, django_capture_on_commit_callbacks, answer
):
    _signs_in(_home(), CASEY, signed_up)
    refuse.add(CASEY)
    refuse.error = {
        "smtp": smtplib.SMTPRecipientsRefused({CASEY: (550, b"no such user")}),
        "ses": SesError("rejected"),
    }[answer]
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    assert statement_again.run() == 0 and mail.outbox == []
    assert FailedWork.objects.get().count == 1


def test_a_corrected_address_gets_the_statement_the_old_one_refused(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    casey = _signs_in(_home(), CASEY, signed_up)
    refuse.add(CASEY)
    refuse.error = smtplib.SMTPRecipientsRefused({CASEY: (550, b"no such user")})
    _month(django_capture_on_commit_callbacks)
    with system_access("test"):
        type(casey.user).objects.filter(pk=casey.user_id).update(email="right@example.com")
    assert statement_again.run() == 1 and _to() == ["right@example.com"]
    assert statement_again.run() == 0 and not FailedWork.objects.exists()
    with system_access("test"):  # changed once more: this month went already
        type(casey.user).objects.filter(pk=casey.user_id).update(email="newest@example.com")
    assert statement_again.run() == 0 and _to() == ["right@example.com"]


def test_a_corrected_address_that_is_refused_too_is_told_to_the_board(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    casey = _signs_in(_home(), CASEY, signed_up)
    refuse |= {CASEY, "wrong@example.com"}
    refuse.error = smtplib.SMTPRecipientsRefused({CASEY: (550, b"no such user")})
    _month(django_capture_on_commit_callbacks)
    with system_access("test"):
        type(casey.user).objects.filter(pk=casey.user_id).update(email="wrong@example.com")
    refuse.error = smtplib.SMTPRecipientsRefused({"wrong@example.com": (550, b"no such user")})
    assert statement_again.run() == 0 and mail.outbox == []
    assert FailedWork.objects.get().count == 1


def test_a_busy_server_is_no_refused_address(signed_up, refuse, django_capture_on_commit_callbacks):
    _signs_in(_home(), CASEY, signed_up)
    refuse.add(CASEY)
    refuse.error = smtplib.SMTPRecipientsRefused({CASEY: (450, b"later")})
    _month(django_capture_on_commit_callbacks)
    assert statement_again.run() == 0 and not FailedWork.objects.exists()
    refuse.clear()
    assert statement_again.run() == 1


def test_an_email_without_a_clear_answer_waits_a_day(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    """The mail service may have taken it."""
    _signs_in(_home(), CASEY, signed_up)
    refuse.add(CASEY)
    refuse.error = TimeoutError()
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    assert statement_again.run() == 0 and not FailedWork.objects.exists()
    with mock.patch.object(statement_again, "UNCLEAR_WAIT", datetime.timedelta(0)):
        assert statement_again.run() == 1


def test_homes_with_nobody_to_email_never_hold_up_the_others(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    for n in range(3):
        _no_login(_home(n + 1), f"Owner {n}", f"owner{n}@example.com")
    _signs_in(_home(9), CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    assert statement_again.run() == 1 and _to() == [CASEY]


def test_homes_that_always_fail_never_hold_up_the_others(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    bad = [f"owner{n}@example.com" for n in range(3)]
    for n, address in enumerate(bad):
        _signs_in(_home(n + 1), address, signed_up)
    _signs_in(_home(9), CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    refuse.update(bad)
    statement_again.run()
    statement_again.run()
    assert _to() == [CASEY]


@pytest.mark.parametrize("channel", ["email", "mail"])
def test_a_statement_the_board_sent_meanwhile_is_enough(
    signed_up, refuse, django_capture_on_commit_callbacks, channel
):
    lot = _home()
    _signs_in(lot, CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    with django_capture_on_commit_callbacks(execute=True):
        statement_send.send(lot, channel=channel, period=statement_send.CURRENT, actor=SYSTEM)
    mail.outbox.clear()
    assert statement_again.run() == 0 and mail.outbox == []
    statement_again.run(timezone.now() + datetime.timedelta(days=6, hours=1))
    assert not FailedWork.objects.exists()


def test_a_household_members_refusal_hides_no_home_from_the_board(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    """Theirs starts the letter's record, which then writes to nobody."""
    lot = _home()
    _signs_in(lot, CASEY, signed_up)
    _household(lot)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    assert _letters() == []
    statement_again.run(timezone.now() + datetime.timedelta(days=6, hours=1))
    assert FailedWork.objects.get().count == 1


def test_a_home_given_up_on_later_is_told_too(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    _signs_in(_home(7), CASEY, signed_up)
    _signs_in(_home(8), MORGAN, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    later = timezone.now() + datetime.timedelta(days=6, hours=1)
    with mock.patch.object(statement_again, "_unreached", lambda m: m.account.lot.number == _low()):
        statement_again.run(later)
    row = FailedWork.objects.get()
    assert row.count == 1
    failed_work._end(row, "closed", later)
    statement_again.run(later)
    assert [r.count for r in FailedWork.objects.order_by("pk")] == [1, 1]
    statement_again.run(later)
    assert FailedWork.objects.count() == 2


def _low():
    from community.models import Lot

    with system_access("test"):
        return Lot.objects.order_by("pk").first().number


# --- It bounced ---------------------------------------------------------------------------


def test_a_bounced_statement_goes_on_paper_once(signed_up, django_capture_on_commit_callbacks):
    lot = _home()
    casey = _signs_in(lot, CASEY, signed_up)
    _signs_in(lot, MORGAN, signed_up)
    _month(django_capture_on_commit_callbacks)
    assert _to() == [CASEY, MORGAN]
    _bounce(CASEY, django_capture_on_commit_callbacks)
    assert _letters() == [[casey.pk]]
    _bounce(CASEY, django_capture_on_commit_callbacks, dedupe="b2")
    assert _letters() == [[casey.pk]]


def test_each_co_owner_whose_email_bounces_gets_one_letter(
    signed_up, django_capture_on_commit_callbacks
):
    lot = _home()
    casey = _no_login(lot, "Casey Madeup", CASEY)
    morgan = _signs_in(lot, MORGAN, signed_up)
    _month(django_capture_on_commit_callbacks)
    _bounce(CASEY, django_capture_on_commit_callbacks)
    _bounce(MORGAN, django_capture_on_commit_callbacks, dedupe="b2")
    assert _letters() == [[casey.pk], [morgan.pk]]


def test_a_bounced_statement_of_an_owner_who_shares_the_address(
    signed_up, django_capture_on_commit_callbacks
):
    """A co-owner with the same email who never answered how to be told has no profile."""
    lot = _home()
    casey = _no_login(lot, "Casey Madeup", CASEY)
    with system_access("test"):
        kit = Person.objects.create(display_name="Kit Madeup", email=CASEY)
    community.record_ownership(person=kit, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    with system_access("test"):
        ContactProfile.objects.filter(person=kit).delete()
    _month(django_capture_on_commit_callbacks)
    _bounce(CASEY, django_capture_on_commit_callbacks)
    assert casey.pk in _letters()[0] and len(_letters()) == 1


def test_a_bounce_brings_no_letter_in_bankruptcy(signed_up, django_capture_on_commit_callbacks):
    from ledger.models_auto import HoldReason

    _signs_in(_home(), CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    held = mock.Mock(reason=HoldReason.BANKRUPTCY)
    with mock.patch("ledger.collection_holds.in_force", lambda lot_id: held):
        _bounce(CASEY, django_capture_on_commit_callbacks)
    assert _letters() == []


def test_a_bankruptcy_hold_placed_while_the_letter_waits_stops_it(
    signed_up, django_capture_on_commit_callbacks
):
    from ledger.models_auto import HoldReason

    _signs_in(_home(), CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    held = mock.Mock(reason=HoldReason.BANKRUPTCY)
    # No hold when the bounce arrives; one when the letter is made.
    with mock.patch("ledger.collection_holds.in_force", side_effect=[None, held]) as asked:
        _bounce(CASEY, django_capture_on_commit_callbacks)
    assert asked.call_count == 2 and _letters() == []


@pytest.mark.parametrize("held", [True, False])
def test_after_a_sale_the_sellers_own_hold_stops_their_letter(
    signed_up, django_capture_on_commit_callbacks, held
):
    lot = _home()
    casey = _signs_in(lot, CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    with system_access("test"):
        account = Account.objects.get(lot=lot)
    send = mock.Mock(target_id=account.pk, period=f"{timezone.localdate():%Y-%m}")
    with (
        mock.patch("ledger.accounts.current_account_id", lambda lot_id: account.pk + 1),
        mock.patch("ledger.collection_holds.bankrupt", lambda pk: held and pk == account.pk),
        mock.patch.object(statement_email, "_owed_a_letter", lambda *a: {casey.pk}),
        mock.patch.object(statement_send, "send") as letter,
    ):
        statement_email.deliver_mail_fallback(send)
    assert letter.called is not held


def test_a_yearly_summary_or_a_discarded_batch_is_not_that_letter(
    signed_up, django_capture_on_commit_callbacks
):
    lot = _home()
    casey = _signs_in(lot, CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    batch = _batch(lot, casey)
    with system_access("test"):
        MailingEvent.objects.create(mailing=batch, kind="discarded")
        StatementSend.objects.create(
            account=Account.objects.get(lot=lot),
            channel="mail",
            period="s2025",
            as_of=timezone.localdate(),
            letters=1,
            mailing=batch,
        )
    _bounce(CASEY, django_capture_on_commit_callbacks)
    assert _letters() == [[casey.pk], [casey.pk]]


def test_an_owner_whose_own_letter_was_not_sent_gets_the_email_again(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    lot = _home()
    casey = _signs_in(lot, CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    batch = _batch(lot, casey)
    with system_access("test"):
        StatementSend.objects.create(
            account=Account.objects.get(lot=lot),
            channel="mail",
            period=f"{timezone.localdate():%Y-%m}",
            as_of=timezone.localdate(),
            letters=1,
            mailing=batch,
        )
        assert statement_again.run() == 0  # the letter waits in Paper mail
        MailingEvent.objects.create(mailing=batch, kind="discarded")
    assert statement_again.run() == 1 and _to() == [CASEY]


def test_an_owner_is_sent_nothing_again_just_after_a_restore(
    signed_up, refuse, django_capture_on_commit_callbacks
):
    _signs_in(_home(), CASEY, signed_up)
    refuse.add("all")
    _month(django_capture_on_commit_callbacks)
    refuse.clear()
    with mock.patch.object(failed_work, "held", return_value=True):
        assert statement_again.run() == 0 and mail.outbox == []
    assert statement_again.run() == 1


def test_a_bounce_and_its_letter_are_kept_together(signed_up, django_capture_on_commit_callbacks):
    """Read once only: when the letter can't be recorded, neither is the bounce."""
    casey = _signs_in(_home(), CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    with (
        mock.patch("ledger.statement_again.bounced", side_effect=OperationalError),
        pytest.raises(OperationalError),
    ):
        _bounce(CASEY, django_capture_on_commit_callbacks)
    _bounce(CASEY, django_capture_on_commit_callbacks)
    assert _letters() == [[casey.pk]]


def test_an_owner_who_went_over_to_mail_before_the_bounce_gets_the_letter(
    signed_up, django_capture_on_commit_callbacks
):
    casey = _signs_in(_home(), CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    with system_access("test"):
        ContactProfile.objects.filter(person=casey).update(
            electronic_notice_consent=False, consent_changed_at=timezone.now()
        )
    _bounce(CASEY, django_capture_on_commit_callbacks)
    assert _letters() == [[casey.pk]]


def test_marked_as_spam_is_no_letter(signed_up, django_capture_on_commit_callbacks):
    """It arrived."""
    _signs_in(_home(), CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    _bounce(CASEY, django_capture_on_commit_callbacks, kind="spam")
    assert _letters() == []


def test_a_household_members_bounce_mails_nobody(signed_up, django_capture_on_commit_callbacks):
    lot = _home()
    _signs_in(lot, CASEY, signed_up)
    _household(lot)
    _month(django_capture_on_commit_callbacks)
    _bounce("kit@example.com", django_capture_on_commit_callbacks)
    assert _letters() == []


def test_a_late_bounce_after_a_newer_statement_or_a_sale_mails_nobody(
    signed_up, django_capture_on_commit_callbacks
):
    newer, sold = _home(7), _home(8)
    _signs_in(newer, CASEY, signed_up)
    _signs_in(sold, MORGAN, signed_up)
    _month(django_capture_on_commit_callbacks)
    with system_access("test"):
        StatementEmail.objects.create(
            account=Account.objects.get(lot=newer), period="2999-01", recipients=1
        )
        buyer = Person.objects.create(display_name="Quinn Buyer")
    community.transfer_lot(
        sold, new_owners=[buyer], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    _bounce(CASEY, django_capture_on_commit_callbacks)
    _bounce(MORGAN, django_capture_on_commit_callbacks, dedupe="b2")
    assert _letters() == []


def test_an_owner_in_the_months_paper_batch_gets_no_second_letter(
    signed_up, django_capture_on_commit_callbacks
):
    """It bounced while the month's run was still going, so the batch took them."""
    lot = _home()
    casey = _signs_in(lot, CASEY, signed_up)
    _month(django_capture_on_commit_callbacks)
    _batch(lot, casey)
    before = len(_letters())
    _bounce(CASEY, django_capture_on_commit_callbacks)
    assert len(_letters()) == before
