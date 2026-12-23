"""SMTP2Go carries what Amazon SES cannot (D-EMAIL-BACKUP): when the backup is
used and when it must not be (an unclear answer, a refusal of the message
itself), the sign-in allowance, going back to SES, the pre-launch message hold,
what is recorded and what a sysadmin sees. Both services are fakes: nothing
reaches the network."""

from __future__ import annotations

import datetime
import json
import urllib.error
from unittest import mock

import pytest
from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMessage, get_connection, send_mail
from django.urls import reverse
from django.utils import timezone

from comms import delivery, email_backup, ses, smtp2go
from comms.models import EmailSendFailure, OutgoingEmail
from comms.tests.test_ses import KEY_ID, OWNER_EMAIL, QUEUE, REGION, SECRET, SMTP2GO_KEY, FakeAws
from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core import health, provider_checks
from core.email import ACCOUNT, KIND_HEADER, EmailUnavailable, signin_mail
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

REFUSED = (403, {"x-amzn-errortype": "AccessDeniedException"}, {})
SERVER = (500, {}, {})
SLOW_DOWN = (429, {}, {})
QUOTA = (400, {"x-amzn-errortype": "LimitExceededException"}, {})
BAD_MESSAGE = (400, {"x-amzn-errortype": "MessageRejected"}, {"message": "Virus found"})

WHEN_COMMITTED = email_backup._when_committed


class FakeRelay:
    """SMTP2Go's /v3 API."""

    def __init__(self):
        self.sent: list[dict] = []
        self.answer = (200, {})

    def __call__(self, url, data, headers, timeout):
        if not url.endswith("/email/send"):
            return 200, b'{"data": {}}'
        status, body = self.answer
        if status != 200:
            return status, json.dumps({"data": body}).encode()
        self.sent.append(json.loads(data))
        found = {"succeeded": 1, "email_id": f"backup-{len(self.sent)}"}
        return 200, json.dumps({"data": found}).encode()


@pytest.fixture
def aws(settings, monkeypatch):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "ses"
    settings.SES_REGION = REGION
    settings.SES_ACCESS_KEY_ID = KEY_ID
    settings.SES_SECRET_ACCESS_KEY = SECRET
    settings.SES_CONFIGURATION_SET = "portal-events"
    settings.SES_QUEUE_URL = QUEUE
    settings.SMTP2GO_API_KEY = SMTP2GO_KEY
    settings.EMAIL_REDIRECT_ALL_TO = ""
    email_backup.clear()
    email_backup._unsettled.clear()
    # A test's own transaction never commits: share the state at once, as after a commit.
    monkeypatch.setattr(email_backup, "_when_committed", lambda write: write())
    fake = FakeAws()
    monkeypatch.setattr(ses, "transport", fake)
    mail.outbox = []
    yield fake
    email_backup.clear()


@pytest.fixture
def relay(aws, monkeypatch):
    fake = FakeRelay()
    monkeypatch.setattr(smtp2go, "transport", fake)
    return fake


def _refuse(aws, answer=REFUSED):
    aws.status["outbound-emails"] = answer


def _raise(monkeypatch, exc):
    def transport(*args, **kwargs):
        raise exc

    monkeypatch.setattr(ses, "transport", transport)


@pytest.fixture(autouse=True)
def _read_the_records():
    with system_access("test: the send records"):
        yield


def _code(to=OWNER_EMAIL):
    with signin_mail():
        return send_mail("Your code", "123456", None, [to])


def _notice(to=OWNER_EMAIL):
    return send_mail("Meeting notice", "Tuesday", None, [to])


def _state(**changes):
    state = {**email_backup.current(), **changes}
    email_backup._here.clear()
    cache.set(email_backup.KEY, state)


def _went_through_backup(recipients: int, *, ago=datetime.timedelta(minutes=5)):
    OutgoingEmail.objects.create(
        ref=f"earlier-{OutgoingEmail.objects.count()}",
        provider="smtp2go",
        mail_kind="other",
        recipients=recipients,
        sent_at=timezone.now() - ago,
    )


# --- When the backup sends --------------------------------------------------------------------


def test_ses_sends_and_the_backup_is_left_alone_while_ses_works(aws, relay):
    assert _code() == 1 and _notice() == 1
    assert len(aws.sent()) == 2 and relay.sent == []
    assert set(OutgoingEmail.objects.values_list("provider", flat=True)) == {"ses"}


@pytest.mark.parametrize("answer", [REFUSED, QUOTA], ids=["keys", "quota"])
def test_what_ses_refuses_goes_through_the_backup_once(aws, relay, answer):
    _refuse(aws, answer)
    assert _notice() == 1
    assert [m["to"] for m in relay.sent] == [[OWNER_EMAIL]]
    row = OutgoingEmail.objects.get()
    assert row.provider == "smtp2go" and row.provider_message_id == "backup-1"
    assert not EmailSendFailure.objects.exists()  # it went: one record, not two


def test_a_connection_never_made_is_safe_to_send_again(relay, monkeypatch):
    _raise(monkeypatch, urllib.error.URLError(ConnectionRefusedError()))
    assert _notice() == 1
    assert len(relay.sent) == 1


@pytest.mark.parametrize("exc", [TimeoutError(), ConnectionResetError()], ids=["timeout", "reset"])
def test_an_unclear_answer_never_sends_an_ordinary_email_twice(relay, monkeypatch, exc):
    _raise(monkeypatch, exc)
    with pytest.raises(EmailUnavailable):
        _notice()
    assert relay.sent == []
    assert EmailSendFailure.objects.get().reason == "network"
    # The next email does not wait for SES to time out again.
    assert _notice("another@example.com") == 1
    assert [m["to"] for m in relay.sent] == [["another@example.com"]]


def test_a_server_error_is_unclear_too(aws, relay):
    _refuse(aws, SERVER)
    with pytest.raises(EmailUnavailable):
        _notice()
    assert relay.sent == []


def test_a_sign_in_code_goes_through_the_backup_even_when_unclear(relay, monkeypatch):
    _raise(monkeypatch, TimeoutError())
    assert _code() == 1
    assert len(relay.sent) == 1


def test_a_refusal_of_the_message_itself_is_not_passed_on(aws, relay):
    _refuse(aws, BAD_MESSAGE)
    with pytest.raises(EmailUnavailable):
        _code()
    assert relay.sent == [] and email_backup.current() is None


def test_the_used_up_daily_quota_is_not_a_request_to_slow_down(aws, relay):
    # AWS sends both as ThrottlingException; only the message tells them apart.
    kind = {"x-amzn-errortype": "ThrottlingException"}
    _refuse(aws, (400, kind, {"message": "Maximum sending rate exceeded"}))
    with pytest.raises(EmailUnavailable):
        _notice()
    _refuse(aws, (400, kind, {"message": "Daily message quota exceeded"}))
    assert _notice() == 1 and len(relay.sent) == 1
    assert email_backup.current()["code"] == "quota"


def test_asked_to_slow_down_only_sign_in_mail_changes_service(aws, relay):
    _refuse(aws, SLOW_DOWN)
    with pytest.raises(EmailUnavailable):
        _notice()
    assert relay.sent == []
    assert _code() == 1 and len(relay.sent) == 1
    assert email_backup.current() is None  # SES is busy, not failing


def test_without_an_smtp2go_key_nothing_changes(aws, relay, settings):
    settings.SMTP2GO_API_KEY = ""
    _refuse(aws)
    with pytest.raises(EmailUnavailable):
        _code()
    assert relay.sent == [] and not email_backup.ready()


def test_the_backup_is_only_for_ses(aws, relay, settings):
    settings.EMAIL_PROVIDER = "smtp2go"
    assert not email_backup.ready()
    assert _notice() == 1 and aws.sent() == []


def test_both_failing_reports_sess_reason(aws, relay):
    _refuse(aws)
    relay.answer = (401, {})
    with pytest.raises(EmailUnavailable) as caught:
        _code()
    assert caught.value.__cause__.NAME == "Amazon SES"
    failure = EmailSendFailure.objects.get()
    assert failure.provider == "ses" and failure.reason == "auth"


def test_while_ses_rests_a_backup_that_refuses_hands_the_email_to_ses(aws, relay):
    _refuse(aws)
    _code()
    del aws.status["outbound-emails"]
    relay.answer = (401, {})
    assert _notice("another@example.com") == 1
    assert OutgoingEmail.objects.filter(provider="ses").count() == 1


def test_a_batch_that_fails_silently_keeps_going_and_records_each(aws, relay):
    _refuse(aws)
    _went_through_backup(email_backup.OTHER_DAY - 1)
    messages = [EmailMessage("Notice", "Text", None, [f"o{n}@example.com"]) for n in range(3)]
    assert get_connection(fail_silently=True).send_messages(messages) == 1
    assert len(relay.sent) == 1
    assert EmailSendFailure.objects.count() == 2


# --- The allowance ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("used", "ago"),
    [
        (email_backup.OTHER_DAY, datetime.timedelta(hours=2)),
        (email_backup.OTHER_MONTH, datetime.timedelta(days=20)),
    ],
    ids=["day", "month"],
)
def test_other_email_stops_at_its_share_and_sign_in_mail_does_not(aws, relay, used, ago):
    _went_through_backup(used, ago=ago)
    _refuse(aws)
    with pytest.raises(EmailUnavailable):
        _notice()
    assert relay.sent == []
    assert _code() == 1 and len(relay.sent) == 1


def test_an_email_to_many_counts_each_recipient(aws, relay):
    _went_through_backup(email_backup.OTHER_DAY - 1)
    _refuse(aws)
    with pytest.raises(EmailUnavailable):
        send_mail("Notice", "Text", None, ["a@example.com", "b@example.com"])
    assert _notice() == 1


def test_email_sent_through_ses_does_not_use_the_allowance(aws, relay):
    OutgoingEmail.objects.create(
        ref="by-ses", provider="ses", mail_kind="other", recipients=500, sent_at=timezone.now()
    )
    assert email_backup.used() == {"day": 0, "month": 0}


def test_account_mail_cannot_wait_and_invitations_can(aws, relay):
    from accounts.invite_email import message

    person = PersonFactory()
    invitation = message(
        person=person, to=OWNER_EMAIL, link="https://example.org/i", expires_at=timezone.now()
    )
    _went_through_backup(email_backup.OTHER_DAY)
    _refuse(aws)
    with pytest.raises(EmailUnavailable), signin_mail():
        invitation.send()
    assert relay.sent == []
    headers = {KIND_HEADER: ACCOUNT}
    assert EmailMessage("Reset", "Text", None, [OWNER_EMAIL], headers=headers).send() == 1


def test_a_failure_undone_with_its_transaction_is_remembered(relay, monkeypatch):
    from django.db import transaction

    _raise(monkeypatch, TimeoutError())
    with pytest.raises(EmailUnavailable), transaction.atomic():
        _notice()
    assert cache.get(email_backup.KEY) is None  # rolled back
    assert _notice() == 1 and len(relay.sent) == 1


def test_an_older_state_put_back_does_not_hide_a_newer_failure(relay, monkeypatch):
    from django.db import transaction

    _raise(monkeypatch, TimeoutError())
    _code()
    _state(retry_at=timezone.now())  # SES is due to be tried
    with pytest.raises(EmailUnavailable), transaction.atomic():
        _notice()
    assert _notice("another@example.com") == 1 and len(relay.sent) == 2


def test_a_committed_failure_is_not_kept_by_the_process(
    aws, relay, django_capture_on_commit_callbacks
):
    _refuse(aws)
    with django_capture_on_commit_callbacks(execute=True):
        _notice()
    assert email_backup.current() is not None
    cache.delete(email_backup.KEY)  # another process cleared it
    assert email_backup.current() is None


def test_the_shared_state_waits_for_the_commit(
    aws, relay, monkeypatch, django_capture_on_commit_callbacks
):
    """0.172.0 review BUG-003: its row is never locked while the backup is asked."""
    monkeypatch.setattr(email_backup, "_when_committed", WHEN_COMMITTED)
    _refuse(aws)
    with django_capture_on_commit_callbacks(execute=True):
        _notice()
        assert len(relay.sent) == 1 and cache.get(email_backup.KEY) is None
        assert email_backup.current() is not None  # this process knows
    assert cache.get(email_backup.KEY)["code"] == email_backup.current()["code"]
    del aws.status["outbound-emails"]
    _state(retry_at=timezone.now())
    with django_capture_on_commit_callbacks(execute=True):
        _notice()
        assert cache.get(email_backup.KEY) is not None
    assert email_backup.current() is None


def test_a_late_commit_never_hides_a_newer_failure(aws, relay):
    _refuse(aws)
    _notice()
    now = cache.get(email_backup.KEY)
    early = datetime.timedelta(minutes=5)
    older = {**now, "retry_at": now["retry_at"] - early, "failed_at": now["failed_at"] - early}
    email_backup._share(older)
    email_backup._over(older)
    assert cache.get(email_backup.KEY) == now


def test_the_backups_failure_is_shown_in_its_own_words(aws, relay):
    _refuse(aws)
    _code()
    relay.answer = (500, {})
    with pytest.raises(EmailUnavailable):
        _notice()
    found = _email_check()
    assert not found.ok and "SMTP2Go's service answered with an error" in found.detail
    assert "SMTP2Go's service" in delivery.overview()["send_problem"]


def test_a_failure_of_the_backup_is_recorded_as_its_own(aws, relay):
    _refuse(aws)
    _notice()
    relay.answer = (500, {})
    with pytest.raises(EmailUnavailable):
        _notice()
    assert EmailSendFailure.objects.get().provider == "smtp2go"


# --- Going back to SES --------------------------------------------------------------------------


def test_ses_is_tried_again_after_its_rest_and_takes_over(aws, relay):
    _refuse(aws)
    _notice()
    tried = len(aws.sent())
    _notice()
    assert len(aws.sent()) == tried and len(relay.sent) == 2  # resting
    del aws.status["outbound-emails"]
    _state(retry_at=timezone.now())
    _notice()
    assert len(relay.sent) == 2 and email_backup.current() is None


def test_the_start_of_the_problem_is_kept_while_it_lasts(aws, relay):
    _refuse(aws)
    _notice()
    since = email_backup.current()["since"]
    _state(retry_at=timezone.now())
    _notice()
    assert email_backup.current()["since"] == since


def test_the_worker_asks_ses_and_ends_an_outage(aws, relay):
    _refuse(aws, SERVER)
    _code()
    aws.status["account"] = SERVER
    assert email_backup.probe() == "down"
    del aws.status["account"]
    assert email_backup.probe() == "answering"
    assert email_backup.current()["retry_at"] <= timezone.now()  # the next email tries SES
    _state(answered_at=timezone.now() - email_backup.SETTLED)
    assert email_backup.probe() == "recovered"
    assert email_backup.current() is None and email_backup.probe() == "off"


def test_an_account_question_that_never_answers_does_not_keep_ses_out(aws, relay):
    _refuse(aws, SERVER)
    _code()
    aws.status["account"] = SERVER
    ago = timezone.now() - email_backup.LONGEST_REST
    _state(failed_at=ago, retry_at=timezone.now())
    assert email_backup.probe() == "down"
    assert email_backup.current()["retry_at"] <= timezone.now()  # the next email tries SES


def test_a_refused_account_question_is_an_answer(aws, relay):
    _refuse(aws, SERVER)
    _code()
    aws.status["account"] = REFUSED  # the policy may lack ses:GetAccount
    assert email_backup.probe() == "answering"


def test_an_email_during_the_question_wins(aws, relay, monkeypatch):
    _refuse(aws, SERVER)
    _code()

    def account():
        email_backup.clear()  # an email went through SES meanwhile
        return {}

    monkeypatch.setattr(ses, "account", account)
    assert email_backup.probe() == "changed" and email_backup.current() is None


def test_another_sending_method_ends_the_problem(aws, relay, settings):
    _refuse(aws, SERVER)
    _code()
    settings.EMAIL_PROVIDER = "smtp2go"
    assert email_backup.probe() == "off" and email_backup.current() is None


def test_an_answering_ses_that_refuses_email_stays_a_problem(aws, relay):
    _refuse(aws)
    _notice()
    assert email_backup.probe() == "off"
    assert email_backup.current()["code"] == "auth"


def test_the_five_minute_task_probes(aws, relay):
    from comms.tasks import poll_email_activity

    _refuse(aws, SERVER)
    _code()
    poll_email_activity(0)
    assert email_backup.current()["answered_at"] is not None


# --- The message hold, the test redirect and the reports ------------------------


def test_the_pre_launch_hold_holds_on_the_backup_too(aws, relay, monkeypatch):
    from comms import mailhold

    _refuse(aws)
    monkeypatch.setattr(mailhold, "hold_emails", lambda messages: [])
    assert _notice() == 0
    assert relay.sent == [] and aws.sent() == []


def test_the_test_redirect_holds_on_the_backup_too(aws, relay, settings):
    settings.EMAIL_REDIRECT_ALL_TO = "inbox@example.org"
    _refuse(aws)
    _notice()
    assert [m["to"] for m in relay.sent] == [["inbox@example.org"]]


def test_the_backups_delivery_reports_are_read(aws, relay):
    assert delivery.providers_to_read() == ["ses"]
    _refuse(aws)
    _notice()
    assert delivery.providers_to_read() == ["ses", "smtp2go"]


# --- What a sysadmin sees ------------------------------------------------------


def _email_check():
    return next(r for r in health.run_checks() if r.key == "email")


def test_the_health_check_says_the_backup_is_in_use(aws, relay, monkeypatch):
    assert _email_check().ok
    _refuse(aws)
    _code()
    found = _email_check()
    assert not found.ok
    assert "AWS refused the keys" in found.detail and "SMTP2Go, the backup" in found.detail
    assert "100 a day and 700 a month" in found.detail
    with monkeypatch.context() as m:
        m.setattr(email_backup, "used", lambda now=None: {"day": 0, "month": 700})
        assert "sign-in email only" in _email_check().detail
    assert OWNER_EMAIL not in found.detail
    health.clear("email")
    assert _email_check().ok


def test_the_test_email_never_passes_on_the_backup(aws, relay, client):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    _refuse(aws)
    page = client.post(reverse("system_status"), {"action": "test_email"}, follow=True)
    assert "The test email was not sent" in page.content.decode()
    assert relay.sent == []


def test_the_scripts_test_email_never_passes_on_the_backup(aws, relay):
    from django.core.management import call_command

    _refuse(aws)
    with pytest.raises(EmailUnavailable):
        call_command("sendtestemail", OWNER_EMAIL)
    assert relay.sent == []


def test_system_administration_shows_the_backup_and_never_a_key(aws, relay, client, settings):
    client.force_login(make_member(roles=[Role.SYSADMIN]))

    def card():
        page = ops_page(client, "system_status").content.decode()
        assert SMTP2GO_KEY not in page
        return page.split('data-testid="email-backup"', 1)[1].split("</dd>", 1)[0]

    assert "Ready" in card() and "In use" not in card()
    _refuse(aws)
    _code()
    assert "In use" in card() and "1 in the last 24 hours" in card()
    settings.SMTP2GO_API_KEY = ""
    assert "None: with an SMTP2Go key" in card()


def test_the_backups_key_is_tested_with_the_other_providers(aws, relay, settings):
    backup = provider_checks.BY_KEY["mail_backup"]
    assert backup.configured() and backup.run().ok
    settings.SMTP2GO_API_KEY = ""
    assert not backup.configured()


def test_the_setup_wizard_and_the_keys_page_name_the_backup(aws, relay, settings):
    from core import credentials, keys_views

    assert "SMTP2Go is the backup" in delivery.setup_status()["text"]
    assert keys_views._is_backup(credentials.BY_KEY["smtp2go"])
    assert not keys_views._is_backup(credentials.BY_KEY["ses"])
    settings.SMTP2GO_API_KEY = ""
    assert "backup" not in delivery.setup_status()["text"]


def test_an_owner_never_sees_the_backup(aws, relay, client):
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("system_status")).status_code in (403, 404)


# --- What the review of 0.172.0 left (catch-up #545, #551) ------------------------------------


def test_an_email_of_an_undone_transaction_still_counts(aws, relay):
    from django.db import transaction

    _refuse(aws)

    class Undone(Exception):
        pass

    with pytest.raises(Undone), transaction.atomic():
        _notice()
        assert email_backup.used()["day"] == 1  # once, not twice
        raise Undone
    assert len(relay.sent) == 1 and not OutgoingEmail.objects.exists()
    assert email_backup.used() == {"day": 1, "month": 1}
    later = timezone.now() + datetime.timedelta(days=2)
    assert email_backup.used(later) == {"day": 0, "month": 1}


def test_a_kept_record_is_counted_once(aws, relay, django_capture_on_commit_callbacks):
    _refuse(aws)
    with django_capture_on_commit_callbacks(execute=True):
        _notice()
    assert email_backup.used() == {"day": 1, "month": 1}


def test_a_lock_that_cannot_be_had_never_costs_the_email(aws, relay, monkeypatch):
    from django.db import OperationalError

    from core import locks

    def refuse(*a):
        raise OperationalError("lock timeout")

    monkeypatch.setattr(locks, "lock", refuse)
    _refuse(aws)
    _notice()
    assert len(relay.sent) == 1 and email_backup.current() is not None


def test_the_stored_state_is_looked_at_and_written_in_one_turn(aws, relay, monkeypatch):
    from core import locks

    taken = []
    real = locks.lock
    monkeypatch.setattr(locks, "lock", lambda *a: (taken.append(a), real(*a)))
    _refuse(aws)
    _notice()
    assert taken == [("comms.email_backup", email_backup.KEY)]


def test_the_email_card_says_when_the_backups_reports_cannot_be_read(aws, relay, client):
    from comms import email_api

    _refuse(aws)
    _notice()  # so its reports are read
    now = timezone.now()
    failure = email_api.EmailApiError("auth", "refused")
    with mock.patch.object(delivery, "_read_window", side_effect=failure):
        delivery._pull_one("smtp2go", main=False, now=now)
        delivery._pull_one("smtp2go", main=False, now=now + datetime.timedelta(minutes=5))
    problem = delivery.backup_reports_problem()
    assert problem == {"since": now, "words": smtp2go.FAILURE_WORDS["auth"]}
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="email-backup-reports"' in page
    counts = {"stored": 0, "hard": 0}
    with mock.patch.object(delivery, "_read_window", return_value=(counts, 0, 1)):
        delivery._pull_one("smtp2go", main=False, now=now)
    assert delivery.backup_reports_problem() is None
