"""Follow-ups to 0.134.0's email for owners without a login (D-NOLOGIN, D-SENDREC):
general notices never use a switched-off login's email (BUG-004); after-commit sends
are kept until they are done (a durable send record, Aikido PR 224); the statement
mailed after a failed email is that account's (Aikido PR 224 round 3); the one-off
statement email has no signed-in links for someone without a login; the voting
extension reaches owners without a login who chose email. All data is fictional."""

from __future__ import annotations

import datetime
import json
from unittest import mock

import pytest
from django.core import mail
from django.utils import timezone

from accounts.models import User
from audit.models import AuditEvent
from comms import after_commit
from comms.models import AfterCommitSend, AfterCommitSendAttempt
from community import services
from community.models import Account, ContactMethod, ContactMethodKind, ContactProfile, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from governance import paper_voting, window
from governance import services as gov
from governance.models import VoteKind
from ledger import statement_email, statement_send

pytestmark = pytest.mark.django_db

DAY = datetime.timedelta(days=1)


def _owner(lot, name, email="", *, consent=None, login=False):
    """A current owner, with no login unless ``login``."""
    if login:
        user = make_member(lots=[lot], email=email)
        with system_access("t"):
            person = Person.objects.get(user=user)
            Person.objects.filter(pk=person.pk).update(display_name=name)
    else:
        with system_access("t"):
            person = Person.objects.create(display_name=name, email=email)
        services.record_ownership(person=person, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    if consent is not None:
        with system_access("t"):
            ContactProfile.objects.update_or_create(
                person=person,
                defaults={
                    "electronic_notice_consent": consent,
                    "consent_changed_at": timezone.now(),
                },
            )
    return person


def _switch_off(person):
    with system_access("t"):
        User.objects.filter(pk=person.user_id).update(is_active=False)


def _vote(*, opened=False):
    board = make_member(board=True)
    services.set_rule(key="vote.quorum_percent", value="50", citation="Bylaws §2.6", actor=board)
    services.set_rule(key="vote.pass_percent", value="51", citation="Bylaws §2.7", actor=board)
    vote = gov.create_vote(
        title="Lakeview fence rule", kind=VoteKind.FORMAL, options=["Yes", "No"], actor=board
    )
    if opened:
        now = timezone.now()
        vote = gov.open_vote(vote, opens_at=now, closes_at=now + 8 * DAY, actor=board)
    return vote, board


# --- BUG-004: a switched-off login gets paper, never email ------------------------------------


def test_general_notices_never_email_a_switched_off_login():
    from ledger import notice_email

    lot = LotFactory()
    morgan = _owner(lot, "Morgan Fictional", "morgan.f@example.com", consent=True, login=True)
    with system_access("t"):
        ContactMethod.objects.create(
            person=morgan,
            kind=ContactMethodKind.EMAIL,
            value="morgan.copy@example.com",
            notices=True,
        )
    emails, _paper = services.owner_notice_recipients()
    assert "morgan.f@example.com" in emails
    _switch_off(morgan)
    with system_access("t"):
        morgan = Person.objects.select_related("user").get(pk=morgan.pk)
    emails, paper = services.owner_notice_recipients()
    assert "morgan.f@example.com" not in emails and "morgan.copy@example.com" not in emails
    assert morgan.pk in {p.pk for p in paper}
    (row,) = [r for r in services.owner_notice_plan() if r["person_id"] == morgan.pk]
    assert row["channel"] == "paper" and row["reason"] == "no_email" and row["emails"] == []
    assert morgan.pk in {
        pid for g in services.paper_mail_groups(lot_id=lot.pk) for pid in g["people"]
    }
    assert notice_email.recipients(lot.pk) == []
    assert lot.pk not in notice_email.recipients_by_lot()
    assert "morgan.f@example.com" not in notice_email.collection_recipients(lot.pk)


# --- D-SENDREC: the voting notice is kept until it is sent -------------------------------------


def _notice_owner():
    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    return lot


def test_the_voting_notice_is_a_send_record_done_once_after_the_commit(
    mailoutbox, django_capture_on_commit_callbacks
):
    lot = _notice_owner()
    vote, _board = _vote()
    with django_capture_on_commit_callbacks(execute=True):
        assert paper_voting.email_notices(vote) == 1
    send = AfterCommitSend.objects.get()
    assert send.kind == AfterCommitSend.VOTE_NOTICE and send.lot_ids == [lot.pk]
    assert (send.target_type, send.target_id) == ("governance.vote", vote.pk)
    assert list(send.attempts.values_list("done", flat=True)) == [True]
    assert [m.to for m in mailoutbox] == [["casey.m@example.com"]]
    # Ids only on the record; never sent twice.
    assert "@" not in json.dumps(send.lot_ids) + send.period
    assert after_commit.run(send.pk) is False
    assert after_commit.sweep(timezone.now() + DAY) == 0
    assert len(mailoutbox) == 1
    assert paper_voting._emailed_already(vote)


def test_a_send_whose_worker_died_is_sent_by_the_sweep(
    mailoutbox, django_capture_on_commit_callbacks
):
    _notice_owner()
    vote, _board = _vote()
    with django_capture_on_commit_callbacks(execute=False):  # the worker died after the commit
        paper_voting.email_notices(vote)
    send = AfterCommitSend.objects.get()
    assert mailoutbox == [] and not send.attempts.exists()
    assert after_commit.sweep() == 0  # a fresh send is left to its first try
    assert after_commit.sweep(timezone.now() + datetime.timedelta(minutes=11)) == 1
    assert [m.to for m in mailoutbox] == [["casey.m@example.com"]]
    assert after_commit.sweep(timezone.now() + DAY) == 0
    # Too old to try again.
    assert not after_commit.pending(timezone.now() + 3 * DAY).exists()


def test_letters_that_keep_failing_are_tried_three_times_without_resending_the_emails(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Aikido PR 233: the letters are a send of their own, so a failure there
    never sends the emails again."""
    _notice_owner()
    other = LotFactory()
    _owner(other, "Morgan Fictional", "morgan.f@example.com", consent=True)
    vote, _board = _vote()
    later = timezone.now() + datetime.timedelta(minutes=11)
    real_send = mail.EmailMessage.send

    def casey_fails(message, *args, **kwargs):
        if message.to == ["casey.m@example.com"]:
            raise OSError("refused")
        return real_send(message, *args, **kwargs)

    with mock.patch.object(
        paper_voting, "_paper_after_failed_email", side_effect=RuntimeError("no letters")
    ):
        with (
            mock.patch("django.core.mail.EmailMessage.send", casey_fails),
            django_capture_on_commit_callbacks(execute=True),
        ):
            paper_voting.email_notices(vote)
        assert after_commit.sweep(later) == 0
        assert after_commit.sweep(later) == 0
        assert after_commit.sweep(later) == 0  # no tries left: nothing runs
    assert [m.to for m in mailoutbox] == [["morgan.f@example.com"]]  # once
    notice = AfterCommitSend.objects.get(kind=AfterCommitSend.VOTE_NOTICE)
    assert list(notice.attempts.values_list("done", flat=True)) == [True]
    letters = AfterCommitSend.objects.get(kind=AfterCommitSend.VOTE_LETTERS)
    assert list(letters.attempts.values_list("done", flat=True)) == [False, False, False]
    event = AuditEvent.objects.get(action="comms.after_commit_send_failed")
    assert event.outcome == "failure"
    assert event.metadata == {"kind": "vote_letters", "send_id": letters.pk, "tries": 3}
    # Once the letters can be made, nothing more is tried (the tries are spent).
    assert after_commit.sweep(later) == 0


def test_a_home_whose_notice_email_failed_gets_its_letter_from_the_send(
    django_capture_on_commit_callbacks,
):
    from comms.models import Mailing, MailingKind

    lot = _notice_owner()
    vote, _board = _vote()
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        paper_voting.email_notices(vote)
    with system_access("t"):
        mailing = Mailing.objects.get(kind=MailingKind.VOTING)
    assert [int(g["lot"]) for g in mailing.groups] == [lot.pk]
    for send in AfterCommitSend.objects.all():
        assert send.attempts.get().done is True
    assert paper_voting.lots_sent_letters(vote) == {lot.pk}


def test_a_retried_notice_never_posts_a_second_letter(django_capture_on_commit_callbacks):
    """Release 0.145 review SIR-504: the notice runs outside a transaction, so its letters send
    is saved before its done attempt; a retry (that write lost) makes no second letters send."""
    lot = _notice_owner()
    vote, _board = _vote()
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        paper_voting.email_notices(vote)
        notice = AfterCommitSend.objects.get(kind=AfterCommitSend.VOTE_NOTICE)
        paper_voting.deliver_notice(notice)  # the worker tries it again
    letters = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_LETTERS)
    assert [s.lot_ids for s in letters] == [[lot.pk]]


def test_send_records_and_attempts_are_append_only(django_capture_on_commit_callbacks):
    _notice_owner()
    vote, _board = _vote()
    with django_capture_on_commit_callbacks(execute=True):
        paper_voting.email_notices(vote)
    send = AfterCommitSend.objects.get()
    attempt = AfterCommitSendAttempt.objects.get()
    for record in (send, attempt):
        with pytest.raises(AppendOnlyError):
            record.save()
        with pytest.raises(AppendOnlyError):
            record.delete()


def test_an_unknown_send_kind_is_refused():
    vote, _board = _vote()
    with pytest.raises(ValueError):
        after_commit.record("nothing", target=vote)


# --- The statement mailed after a failed email is that account's --------------------------------


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def test_the_mailed_fallback_names_the_account_and_its_month(django_capture_on_commit_callbacks):
    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    account = _account(lot)
    long_ago = timezone.localdate().replace(day=1) - datetime.timedelta(days=400)
    with system_access("t"):
        Account.objects.filter(pk=account.pk).update(opened_on=long_ago.replace(day=1))
        account.refresh_from_db()
    with (
        mock.patch("ledger.statement_send.send") as mailed,
        django_capture_on_commit_callbacks(execute=True),
    ):
        statement_email._mail_after_failed_email(account, year=long_ago.year, month=long_ago.month)
    kwargs = mailed.call_args.kwargs
    assert kwargs["account"] == account and kwargs["actor"] is SYSTEM
    # More than a year back, still that month (Aikido PR 224 round 3).
    assert kwargs["period"] == f"{long_ago.year:04d}-{long_ago.month:02d}"
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.STATEMENT_MAIL)
    assert (send.target_type, send.target_id) == ("community.account", account.pk)


def test_the_mailed_fallback_really_mails_as_the_system(django_capture_on_commit_callbacks):
    """Aikido PR 233: no mock of the send: the system's send is recorded
    (no sender) and its letter waits in Paper mail."""
    from ledger.models import StatementSend

    lot = LotFactory(street_address="7 Lakeview Lane\nAnytown, PA 19380")
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    account = _account(lot)
    today = timezone.localdate()
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        mock.patch("comms.services.send_if_service_ready") as service,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert statement_email.send_for_account(account, year=today.year, month=today.month) == 0
    # The letter waits in Paper mail for the board (the service's records name a person).
    service.assert_not_called()
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.STATEMENT_MAIL)
    assert list(send.attempts.values_list("done", flat=True)) == [True]
    with system_access("t"):
        record = StatementSend.objects.get(account=account)
    assert record.sent_by is None and record.channel == "mail" and record.letters == 1
    assert record.mailing_id is not None
    (row,) = statement_send.history(lot.pk)
    assert row["by"] == "The portal"
    event = AuditEvent.objects.get(action="ledger.statement_sent")
    assert event.actor_id is None


@pytest.mark.usefixtures("fixed_day")
def test_the_fallback_period_stays_inside_the_account():
    lot = LotFactory()
    _owner(lot, "Casey Madeup", consent=True)
    account = _account(lot)
    today = timezone.localdate()
    opened = (today.replace(day=1) - datetime.timedelta(days=500)).replace(day=1)
    with system_access("t"):
        Account.objects.filter(pk=account.pk).update(opened_on=opened)
        account.refresh_from_db()
    before = opened - datetime.timedelta(days=1)
    old = opened + datetime.timedelta(days=40)
    cur = statement_send.CURRENT
    assert statement_send.fallback_period(account, f"{old:%Y-%m}") == f"{old:%Y-%m}"
    assert statement_send.fallback_period(account, f"{before:%Y-%m}") == cur
    assert statement_send.fallback_period(account, f"{today:%Y-%m}") == cur
    for bad in ("", "2025-13", "x", "2025-1"):
        assert statement_send.fallback_period(account, bad) == cur
    # The page offers a year; only the system's fallback reads further back.
    with pytest.raises(statement_send.StatementSendError):
        statement_send.read_period(account, f"{old:%Y-%m}")
    assert statement_send.read_period(account, f"{old:%Y-%m}", any_month=True)[0] == f"{old:%Y-%m}"


def test_only_the_system_names_an_account_and_only_this_homes():
    lot, other = LotFactory(), LotFactory()
    _owner(lot, "Casey Madeup", consent=False)
    _owner(other, "Morgan Fictional", consent=False)
    board = make_member(board=True)
    with pytest.raises(statement_send.StatementSendError, match="account page"):
        statement_send.plan(
            lot, channel="mail", period="current", actor=board, account=_account(lot)
        )
    with pytest.raises(statement_send.StatementSendError, match="not this home"):
        statement_send.plan(
            lot, channel="mail", period="current", actor=SYSTEM, account=_account(other)
        )


def test_a_home_sold_since_mails_the_old_account_to_its_own_owners_only():
    lot = LotFactory()
    casey = _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    old_account = _account(lot)
    with system_access("t"):
        Account.objects.filter(pk=old_account.pk).update(closed_on=timezone.localdate())
        old_account.refresh_from_db()
        new_account = Account.objects.create(
            lot=lot, number="NEW-1", opened_on=timezone.localdate()
        )
    assert statement_send.current_account(lot) == new_account
    with mock.patch(
        "community.services.former_owner_address", return_value="9 Hillcrest Road\nAnytown"
    ):
        p = statement_send.plan(
            lot, channel="mail", period="current", actor=SYSTEM, account=old_account
        )
    assert p.account == old_account and p.emails == []
    assert [g["people"] for g in p.letters] == [[casey.pk]]
    assert p.letters[0]["address"].startswith("9 Hillcrest") and p.letters[0]["fixed"]
    with pytest.raises(statement_send.StatementSendError, match="by mail"):
        statement_send.plan(
            lot, channel="email", period="current", actor=SYSTEM, account=old_account
        )


# --- The one-off statement email without a login ---------------------------------------------


def test_the_one_off_statement_email_has_no_signed_in_links_without_a_login(mailoutbox):
    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    _owner(lot, "Morgan Fictional", "morgan.f@example.com", consent=True, login=True)
    board = make_member(board=True)
    statement_send.send(lot, channel="email", period="current", actor=board)
    by_to = {m.to[0]: m.body for m in mailoutbox}
    assert set(by_to) == {"casey.m@example.com", "morgan.f@example.com"}
    casey, morgan = by_to["casey.m@example.com"], by_to["morgan.f@example.com"]
    for path in ("/my/account", "/my/profile", "my_account", "my_profile"):
        assert path not in casey
    assert "Activate your portal account" in casey
    assert "To get them by mail again, contact the association" in casey
    assert "See your account online:" in morgan and "My profile" in morgan


# --- The voting extension reaches owners without a login --------------------------------------


def test_the_extension_email_reaches_owners_without_a_login_who_chose_email(
    mailoutbox, django_capture_on_commit_callbacks
):
    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    _owner(LotFactory(), "Pat Paperonly", "pat.p@example.com", consent=False)
    member = make_member(lots=[LotFactory()], email="riley@example.com")
    with django_capture_on_commit_callbacks(execute=True):  # the opening notice goes
        vote, board = _vote(opened=True)
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    by_to = {m.to[0]: m.body for m in mailoutbox}
    assert "pat.p@example.com" not in by_to  # a paper home is not written to again
    assert member.email in by_to and "Sign in to vote" in by_to[member.email]
    casey = by_to["casey.m@example.com"]
    assert "Snow day" in casey and "now closes" in casey
    assert "Sign in to vote" not in casey
    assert "activate your account with the activation code" in casey
    event = AuditEvent.objects.get(action="vote.extension_emailed_without_login")
    assert event.metadata == {"kind": "vote", "recipients": 1}


def test_a_home_whose_opening_notice_went_on_paper_is_not_emailed_the_extension(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Aikido PR 233: its opening email failed, so it is a paper home."""
    lot = _notice_owner()
    vote, board = _vote(opened=True)
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        paper_voting.email_notices(vote)
    assert paper_voting.lots_sent_letters(vote) == {lot.pk}
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    assert "casey.m@example.com" not in {m.to[0] for m in mailoutbox}
    assert not AuditEvent.objects.filter(action="vote.extension_emailed_without_login").exists()


def test_a_home_whose_letters_were_given_up_on_is_emailed_the_extension(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Aikido PR 233 round 2: neither its email nor its letters went out, so
    the extension email is its only way to hear of the new deadline."""
    lot = _notice_owner()
    vote, board = _vote()
    later = timezone.now() + datetime.timedelta(minutes=11)
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        mock.patch.object(
            paper_voting, "_paper_after_failed_email", side_effect=RuntimeError("no letters")
        ),
    ):
        with django_capture_on_commit_callbacks(execute=True):
            now = timezone.now()
            vote = gov.open_vote(vote, opens_at=now, closes_at=now + 8 * DAY, actor=board)
        assert paper_voting.lots_sent_letters(vote) == {lot.pk}  # still trying
        after_commit.sweep(later)
        after_commit.sweep(later)
    assert paper_voting.lots_sent_letters(vote) == set()  # given up on
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    assert "casey.m@example.com" in {m.to[0] for m in mailoutbox}


def test_a_home_whose_letter_batch_was_not_sent_is_emailed_the_extension(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Aikido PR 233 round 2: a discarded batch never reached the home."""
    from comms.models import Mailing, MailingEvent, MailingEventKind, MailingKind

    lot = _notice_owner()
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vote, board = _vote(opened=True)
    assert paper_voting.lots_sent_letters(vote) == {lot.pk}
    with system_access("test: discard the batch"):
        for mailing in Mailing.objects.filter(kind=MailingKind.VOTING):
            MailingEvent.objects.create(
                mailing=mailing, kind=MailingEventKind.DISCARDED, recorded_by=board
            )
    assert paper_voting.lots_sent_letters(vote) == set()
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    assert "casey.m@example.com" in {m.to[0] for m in mailoutbox}


def test_the_extension_email_is_kept_and_tried_again_until_it_goes(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Catch-up #283 (0.140.0 review BUG-005): the extension email to owners without a
    login is an after-commit send kept until done, not a send at commit that a dead worker
    or a failing mail service loses."""
    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    with django_capture_on_commit_callbacks(execute=True):
        vote, board = _vote(opened=True)
    mailoutbox.clear()
    with (
        mock.patch("django.core.mail.message.EmailMessage.send", side_effect=OSError("down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    send = AfterCommitSend.objects.get(kind=AfterCommitSend.VOTE_EXTENSION)
    assert send.earlier_at is not None and send.target_id == vote.pk
    assert "casey.m@example.com" not in {m.to[0] for m in mailoutbox}
    assert after_commit.sweep(now=timezone.now() + datetime.timedelta(minutes=11)) == 1
    casey = next(m.body for m in mailoutbox if m.to[0] == "casey.m@example.com")
    assert "Snow day" in casey and "it was" in casey


def test_one_refused_extension_address_never_stops_the_other_homes(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Release review SIR-002: each address on its own; a home none of whose addresses took
    it is tried again in a send of its own, so the homes reached are never emailed twice."""
    from django.core.mail import send_mail as real

    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    _owner(LotFactory(), "Pat Madeup", "pat.m@example.com", consent=True)
    with django_capture_on_commit_callbacks(execute=True):
        vote, board = _vote(opened=True)
    mailoutbox.clear()

    def refuse_pat(subject, body, sender, to, **kw):
        if to == ["pat.m@example.com"]:
            raise OSError("refused")
        return real(subject, body, sender, to, **kw)

    with (
        mock.patch("django.core.mail.send_mail", side_effect=refuse_pat),
        django_capture_on_commit_callbacks(execute=True),
    ):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    assert "casey.m@example.com" in {m.to[0] for m in mailoutbox}
    again = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION).order_by("pk")
    assert again.count() == 2 and again.last().lot_ids and again.last().earlier_at
    # Release 0.145 review SIR-507: the missed homes' send is left to the sweep, never tried
    # again the same second.
    assert not again.last().attempts.exists()
    mailoutbox.clear()
    after_commit.sweep(now=timezone.now() + datetime.timedelta(minutes=11))
    assert [m.to[0] for m in mailoutbox] == ["pat.m@example.com"]


def test_a_home_still_getting_its_opening_notice_is_not_emailed_the_extension_first(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Catch-up #283 (0.140.0 review BUG-005): the opening notice email is still being
    tried, so the extension does not reach that home before it; the notice carries the new
    deadline when it goes."""
    lot = _notice_owner()
    vote, board = _vote(opened=True)  # its notice send has not been tried yet
    assert paper_voting.lots_notice_pending(vote) == {lot.pk}
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    assert "casey.m@example.com" not in {m.to[0] for m in mailoutbox}


def test_a_held_home_hears_of_the_extension_once_its_notice_is_done(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Catch-up #311: the home whose notice was still being tried is held in an extension
    send of its own, tried again while that notice is pending, and emailed once the notice
    is done (or given up), never skipped."""
    from comms import after_commit

    lot = _notice_owner()
    vote, board = _vote(opened=True)
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    (held,) = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION, lot_ids=[lot.pk])
    # Release 0.145 review SIR-502: made outside a transaction on the worker, the held send
    # is left to the sweep, never tried (and failed) the moment it is made.
    assert not held.attempts.exists()
    mailoutbox.clear()
    assert after_commit.run(held.pk) is False  # its notice is still being tried
    assert mailoutbox == []
    (notice,) = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_NOTICE)
    after_commit._record_attempt(notice.pk, True)
    assert after_commit.run(held.pk) is True
    assert "casey.m@example.com" in {m.to[0] for m in mailoutbox}


def test_a_retried_extension_never_holds_or_emails_a_held_home_twice(
    mailoutbox, django_capture_on_commit_callbacks, monkeypatch
):
    """Stand-in review SIR-007: the main extension send fails (mail down) after holding a
    home for its notice; its retry neither holds that home again nor emails it."""
    held_lot = _notice_owner()
    vote, board = _vote(opened=True)
    other = LotFactory()
    _owner(other, "Robin Madeup", "robin.m@example.com", consent=True)
    from governance import paper_voting

    monkeypatch.setattr(paper_voting, "lots_notice_pending", lambda target: {held_lot.pk})
    import django.core.mail as dj_mail

    real = dj_mail.send_mail

    def down(*args, **kwargs):
        raise OSError("mail down")

    monkeypatch.setattr("django.core.mail.send_mail", down)
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    (main,) = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION, lot_ids=[])
    # As on the worker, the handler runs outside a transaction: what it records stays
    # although it fails (called directly here).
    with pytest.raises(RuntimeError):
        window.deliver_extension(main)  # mail still down
    monkeypatch.setattr("django.core.mail.send_mail", real)
    mailoutbox.clear()
    monkeypatch.setattr(paper_voting, "lots_notice_pending", lambda target: set())
    window.deliver_extension(main)
    held = AfterCommitSend.objects.filter(
        kind=AfterCommitSend.VOTE_EXTENSION, lot_ids=[held_lot.pk]
    )
    assert held.count() == 1
    assert "casey.m@example.com" not in {m.to[0] for m in mailoutbox}


def test_a_masked_test_copy_never_carries_productions_sends():
    """Aikido PR 233: production's pending sends are never swept on the test box."""
    from core import maskcopy_fields

    for label in ("comms.AfterCommitSend", "comms.AfterCommitSendAttempt"):
        assert label in maskcopy_fields.DROPPED
    order = list(maskcopy_fields.DROP_ORDER)
    assert order.index("comms.AfterCommitSendAttempt") < order.index("comms.AfterCommitSend")


def test_an_emailing_send_runs_outside_the_attempts_transaction(mailoutbox):
    """Catch-up #296: the voting notice and extension handlers run with no transaction around
    them, so the mail service's own delivery records for emails that went survive a handler
    that fails later; one attempt at a time still (a session advisory lock). The test's own
    transaction is hidden from the code, as on the worker, where none is open."""
    from django.db import connection

    from core.locks import row_key, table_key

    seen = []

    def handler(send):
        seen.append(connection.in_atomic_block)
        raise RuntimeError("failed after sending")

    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    vote, _board = _vote(opened=False)
    send = AfterCommitSend.objects.create(
        kind=AfterCommitSend.VOTE_NOTICE,
        target_type=vote._meta.label_lower,
        target_id=vote.pk,
        lot_ids=[],
    )
    with (
        mock.patch.object(after_commit, "_handler", return_value=handler),
        mock.patch.object(connection, "in_atomic_block", False),
        mock.patch.object(after_commit.transaction, "atomic") as atomic,
        mock.patch.object(after_commit, "lock"),  # the record's lock needs a real transaction
    ):
        atomic.return_value.__enter__.return_value = None
        atomic.return_value.__exit__.return_value = False
        assert after_commit.run(send.pk) is False
        # The handler ran first, with no transaction opened around it; the attempt was
        # recorded after, in its own.
        assert seen == [False] and atomic.call_count == 1
    assert list(send.attempts.values_list("done", flat=True)) == [False]
    # Another worker holding the send's lock: this attempt does nothing.
    from django.db import connections

    other = connections.create_connection("default")
    try:
        with other.cursor() as cursor:
            key = [table_key("comms_after_commit_send"), row_key(send.pk)]
            cursor.execute("SELECT pg_advisory_lock(%s, %s)", key)
            with (
                mock.patch.object(after_commit, "_handler", return_value=handler),
                mock.patch.object(connection, "in_atomic_block", False),
            ):
                assert after_commit.run(send.pk) is False
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", key)
    finally:
        other.close()
    assert seen == [False] and send.attempts.count() == 1


def test_a_held_extension_waits_for_letters_still_being_tried_without_using_its_tries(
    mailoutbox, django_capture_on_commit_callbacks, monkeypatch
):
    """Catch-up #325 (CodeRabbit on 0.145): a home whose opening letters are still being
    tried is held, not skipped; waiting uses none of the send's tries, and once the
    letters are given up the home is emailed the extension after all."""
    lot = _notice_owner()
    vote, board = _vote(opened=True)
    trying = {lot.pk}
    monkeypatch.setattr(paper_voting, "lots_notice_pending", lambda target: set())
    monkeypatch.setattr(paper_voting, "lots_letters_trying", lambda target: set(trying))
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    (held,) = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION, lot_ids=[lot.pk])
    mailoutbox.clear()
    for _ in range(after_commit.MAX_TRIES + 1):
        assert after_commit.run(held.pk) is False
    assert not held.attempts.exists() and mailoutbox == []
    trying.clear()  # the letters were given up: no batch, no letter
    assert after_commit.run(held.pk) is True
    assert "casey.m@example.com" in {m.to[0] for m in mailoutbox}


def test_an_owner_of_two_homes_gets_one_extension_email(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Catch-up #325: one email per address, its result counting for every home."""
    one, two = LotFactory(), LotFactory()
    person = _owner(one, "Casey Madeup", "casey.m@example.com", consent=True)
    services.record_ownership(person=person, lot=two, start_date=days_ago(300), actor=SYSTEM)
    with django_capture_on_commit_callbacks(execute=True):
        vote, board = _vote(opened=True)
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    assert [m.to[0] for m in mailoutbox].count("casey.m@example.com") == 1
    rows = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION)
    assert not [row.pk for row in rows if len(row.lot_ids or []) == 1]


def test_an_extension_email_accepted_for_no_one_is_not_counted_as_sent(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Catch-up #325: a send returning 0 without raising reached no one (the pre-launch
    hold excepted): the home is tried again, and the audit counts no recipient."""
    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    with django_capture_on_commit_callbacks(execute=True):
        vote, board = _vote(opened=True)
    with (
        mock.patch("django.core.mail.send_mail", return_value=0),
        mock.patch("comms.mailhold.held_on_purpose", return_value=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    (main,) = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION)
    assert list(main.attempts.values_list("done", flat=True)) == [False]
    assert not AuditEvent.objects.filter(action="vote.extension_emailed_without_login").exists()


def test_a_hold_switched_on_after_the_send_excuses_no_extension_email(
    mailoutbox, django_capture_on_commit_callbacks
):
    """#482: a copy that did not go for another reason is tried again, though the message
    hold came on before anyone looked."""
    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    with django_capture_on_commit_callbacks(execute=True):
        vote, board = _vote(opened=True)
    held = []

    def fails(*args, **kwargs):
        held.append(True)
        return 0

    with (
        mock.patch("django.core.mail.send_mail", side_effect=fails),
        mock.patch("comms.mailhold.held_on_purpose", side_effect=lambda address: bool(held)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        window.extend(vote, closes_at=vote.closes_at + 2 * DAY, reason="Snow day", actor=board)
    (main,) = AfterCommitSend.objects.filter(kind=AfterCommitSend.VOTE_EXTENSION)
    assert held and list(main.attempts.values_list("done", flat=True)) == [False]
