"""After a restore from a backup the portal has forgotten the payments made
since it (review 2026-12-25, core/restored.py, payments/restore_catchup.py):
automatic payments charge nothing new and nobody is chased until it has asked
the payment service what was paid. With nothing missing the jobs resume by
themselves; otherwise the board gets the list and a sysadmin resumes them.

The "restore" here is a rollback to a savepoint taken where the backup was,
then the mark ``restore-portal.sh`` leaves. A fake stands in for the payment
service: nothing reaches the network."""

import datetime
import html
import time
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from audit.services import record_event
from comms.models import BoardNotice
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import environment, restored
from core.scoping import system_access
from payments import autopay, autopay_pause, restore_catchup
from payments.models import AutopayAttempt, PendingCheckout, StripePayment
from payments.tests.test_autopay import _enrol, _intent_posts, _post_dues

pytestmark = pytest.mark.django_db

URL = reverse("backup_restore")


def _stamp(hours_ago: int = 30) -> str:
    """A backup's name, as backup.sh writes it (UTC, to the minute)."""
    return (timezone.now() - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H%MZ")


def _notices() -> list[str]:
    """What the board was told: emails that went, then notices still waiting."""
    waiting = BoardNotice.objects.exclude(subject="").order_by("id")
    return [m.subject for m in mail.outbox] + [n.subject for n in waiting]


def _told(subject: str) -> list:
    return [m for m in mail.outbox if subject in m.subject]


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


@pytest.fixture
def lost_charge(client, aw, django_capture_on_commit_callbacks):
    """The month's automatic payment was taken after the backup, then the
    backup was restored more than a day later."""
    _enrol(client, aw, "card")
    _post_dues(aw)
    backup = transaction.savepoint()  # the nightly backup, before the due day's run
    with django_capture_on_commit_callbacks(execute=True):
        autopay.run()
    assert len(_intent_posts(aw["fake"])) == 1  # the owner's card was charged
    transaction.savepoint_rollback(backup)  # Restore from a backup
    aw["fake"].idempotent.clear()  # over 24 hours later: the same key is a new charge
    with system_access("t"):
        assert AutopayAttempt.objects.count() == 0  # the portal has forgotten the charge
    restored.mark(_stamp())  # restore-portal.sh: manage.py mark_restored
    mail.outbox.clear()  # the receipt of the payment the restore forgot
    return aw


def test_a_restore_older_than_a_day_never_charges_the_month_again(
    lost_charge, django_capture_on_commit_callbacks
):
    aw = lost_charge
    assert autopay_pause.paused() and autopay_pause.paused_now()
    with django_capture_on_commit_callbacks(execute=True):
        autopay.charge_due(aw["due"] + datetime.timedelta(days=2))
        autopay.run()
    charges = _intent_posts(aw["fake"])
    assert len(charges) == 1, f"the card was charged {len(charges)} times for one month"


def test_a_missing_payment_is_listed_for_the_board_and_the_hold_stays(
    lost_charge, django_capture_on_commit_callbacks
):
    aw = lost_charge
    with django_capture_on_commit_callbacks(execute=True):
        assert restore_catchup.run() == "missing"
        assert restore_catchup.run() == "missing"  # the next quarter hour
    assert restored.holding_now()
    sent = _told("Restored from a backup: 1 online payment(s) to record again")
    assert sent and len(mail.outbox) == len(sent)  # told once, not every quarter hour
    assert len({tuple(m.to) for m in sent}) == len(sent)
    body = sent[0].body
    assert "1 Alpha Way" in body and "$206.00" in body  # with the card surcharge
    assert "Resume automatic jobs" in body
    assert "without the surcharge" in body
    told = AuditEvent.objects.filter(action=restored.MISSING_TOLD)
    assert [e.metadata["missing"] for e in told] == [1]  # once, a count only
    with system_access("t"):
        assert StripePayment.objects.count() == 0  # nothing was recorded by a guess
    with django_capture_on_commit_callbacks(execute=True):
        autopay.charge_due(aw["due"] + datetime.timedelta(days=2))
    assert len(_intent_posts(aw["fake"])) == 1


def test_with_no_payment_missing_the_jobs_resume_by_themselves(
    client, aw, django_capture_on_commit_callbacks
):
    _enrol(client, aw, "card")
    _post_dues(aw)
    restored.mark(_stamp(hours_ago=3))  # restored before the due day's run
    assert environment.paused("autopay") and environment.paused("courtesy_reminders")
    with django_capture_on_commit_callbacks(execute=True):
        assert restore_catchup.run() == "resumed"
    assert not restored.holding_now() and not environment.paused("autopay")
    assert _told("Restored from a backup: no payment was lost")
    event = AuditEvent.objects.get(action=restored.RESUMED)
    assert event.actor is None
    assert event.metadata["missing"] == 0 and event.metadata["by_person"] is False
    with django_capture_on_commit_callbacks(execute=True):
        assert restore_catchup.run() == ""  # nothing held any more
        autopay.run()
    assert len(_intent_posts(aw["fake"])) == 1  # the month is charged, once


def test_a_payment_recorded_by_hand_with_its_reference_is_no_longer_missing(
    lost_charge, django_capture_on_commit_callbacks
):
    """What the board's email asks for ends the hold by itself."""
    from ledger import services as ledger

    aw = lost_charge
    (missing,) = restore_catchup.missing_since(timezone.now() - datetime.timedelta(days=2))
    with django_capture_on_commit_callbacks(execute=True):
        ledger.record_payment(
            lot=aw["lot"],
            amount_cents=missing.amount_cents,
            received_on=timezone.localdate(),
            method="other",
            reference=missing.payment_id,
            actor=aw["board"],
        )
        assert restore_catchup.run() == "resumed"
    assert not restored.holding_now()


def test_a_payment_recorded_on_another_home_is_still_missing(lost_charge):
    from ledger import services as ledger

    aw = lost_charge
    since = timezone.now() - datetime.timedelta(days=2)
    (missing,) = restore_catchup.missing_since(since)
    ledger.record_payment(
        lot=LotFactory(),
        amount_cents=missing.amount_cents,
        received_on=timezone.localdate(),
        method="other",
        reference=missing.payment_id,
        actor=aw["board"],
    )
    assert restore_catchup.missing_since(since) == [missing]


@pytest.mark.parametrize("status", ["succeeded", "processing"])
def test_a_payment_the_portal_still_follows_is_never_listed(
    client, aw, status, django_capture_on_commit_callbacks
):
    """Started before the backup and paid after it: the portal records it by
    itself, so the board is not asked to (it would be credited twice)."""
    from payments import stripe_api

    _enrol(client, aw, "card")
    _post_dues(aw)
    down = stripe_api.StripeError(503, "down")
    with (
        mock.patch.object(stripe_api, "retrieve_payment_intent", side_effect=down),
        django_capture_on_commit_callbacks(execute=True),
    ):
        autopay.run()  # taken, and not read back yet
    (intent,) = aw["fake"].intents.values()
    intent["status"] = status
    since = timezone.now() - datetime.timedelta(days=2)
    if status == "processing":
        assert restore_catchup.missing_since(since) == []
        return
    with pytest.raises(restore_catchup.StillRecording):
        restore_catchup.missing_since(since)  # the hold stays until it is recorded
    restored.mark(_stamp())
    with (
        mock.patch.object(restore_catchup, "RECORDING_TOLD_AFTER", datetime.timedelta(0)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert restore_catchup.run() == restore_catchup.run() == "waiting"
    (told, *_more) = _told("Restored from a backup: automatic jobs are still waiting")
    assert "don't record it by hand" in told.body

    # Also beside another payment that is missing.
    aw["fake"].intents["pi_other"] = {
        **intent,
        "id": "pi_other",
        "metadata": {**intent["metadata"], "nonce": "another"},
    }
    assert len(restore_catchup.missing_since(since)) == 1
    admin = make_member(roles=[Role.SYSADMIN])
    _mfa(client, admin)
    with django_capture_on_commit_callbacks(execute=True):
        page = client.post(URL, {"action": "resume_jobs"}, follow=True).content.decode()
    (told, *_more) = _told("Restored from a backup: automatic jobs were resumed")
    for words in (html.unescape(page), told.body):
        assert "don't record it by hand" in words
        assert "could not be asked" not in words


def test_a_key_alone_is_enough_to_ask(aw):
    """The backup may be from before the first online payment."""
    with (
        mock.patch("core.features.enabled", return_value=False),
        system_access("t"),
    ):
        assert not PendingCheckout.objects.exists()
        assert restore_catchup._online_payments_used()


def test_resuming_without_an_answer_says_that_nothing_could_be_checked(
    lost_charge, django_capture_on_commit_callbacks
):
    from payments import stripe_api

    admin = make_member(roles=[Role.SYSADMIN])
    down = stripe_api.StripeError(503, "down")
    with (
        mock.patch.object(stripe_api, "list_payment_intents", side_effect=down),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert restore_catchup.resume_by_person(admin) == restore_catchup.Resumed(None)
    assert AuditEvent.objects.get(action=restored.RESUMED).metadata["missing"] is None
    (told, *_more) = _told("Restored from a backup: automatic jobs were resumed")
    assert "could not be asked" in told.body


def test_owners_are_not_told_the_board_paused_what_the_restore_holds(aw):
    restored.mark(_stamp())
    assert "by the board" not in autopay_pause.owner_line()
    request = mock.Mock(user=aw["board"])
    assert "after the restore" in autopay_pause.board_context(request)["opening_wait"]
    restored.resume()
    assert autopay_pause.owner_line() == autopay_pause.OWNER_LINE


def test_the_hold_stays_while_the_payment_service_cannot_be_asked(
    lost_charge, django_capture_on_commit_callbacks
):
    from payments import stripe_api

    with mock.patch.object(
        stripe_api, "list_payment_intents", side_effect=stripe_api.StripeError(503, "down")
    ):
        assert restore_catchup.run() == "waiting"
        assert restored.holding_now() and _notices() == []
        # Still no answer hours later: the board hears about it, once.
        with (
            mock.patch.object(restore_catchup, "WAIT_TOLD_AFTER", datetime.timedelta(0)),
            django_capture_on_commit_callbacks(execute=True),
        ):
            assert restore_catchup.run() == restore_catchup.run() == "waiting"
    assert restored.holding_now()
    assert len(_told("Restored from a backup: automatic jobs are still waiting")) == 1


def test_a_community_without_online_payments_resumes_at_once(db):
    restored.mark(_stamp())
    assert restored.holding_now()
    assert restore_catchup.run() == "resumed"
    assert not restored.holding_now()
    assert _notices() == ["Restored from a backup: automatic jobs are running again"]


def test_late_fees_and_unfinished_sends_wait_too(aw, monkeypatch):
    from comms import tasks as comms_tasks
    from ledger import tasks as ledger_tasks

    restored.mark(_stamp())
    posted, resumed = [], []
    monkeypatch.setattr(ledger_tasks, "rule", lambda key: True)
    monkeypatch.setattr("ledger.late_fee_auto.run", lambda: posted.append(1) or 1)
    monkeypatch.setattr("comms.service_send.resume_stalled", lambda: resumed.append(1) or 1)
    texts, plans = [], []
    monkeypatch.setattr("comms.texts.send_queued", lambda: texts.append(1) or {})
    monkeypatch.setattr("ledger.payment_plans.check_plans", lambda: plans.append(1) or {})
    comms_tasks.texts_sweep(0)
    ledger_tasks.payment_plans(0)
    assert texts == plans == []
    assert ledger_tasks.late_fees(0) == 0 and posted == []
    assert comms_tasks.resume_print_mail_sends(0) == 0 and resumed == []
    restored.resume()
    comms_tasks.texts_sweep(0)
    ledger_tasks.payment_plans(0)
    assert texts == plans == [1]
    assert ledger_tasks.late_fees(0) == 1
    assert comms_tasks.resume_print_mail_sends(0) == 1


def test_statements_of_a_month_posted_during_the_hold_are_queued_again(
    client, aw, monkeypatch, django_capture_on_commit_callbacks
):
    queued = []
    monkeypatch.setattr(
        "ledger.tasks.send_statement_emails.defer", lambda **kw: queued.append(kw) or 1
    )
    with django_capture_on_commit_callbacks(execute=True):
        _post_dues(aw)  # before the restore: its statements went out in their time
    restored.mark(_stamp(hours_ago=3))
    queued.clear()
    record_event("ledger.assessments_posted", actor=None, metadata={"period": "2026-12"})
    first_owner = {"period": "2026-11", "lots": 1, "prorated": 1}  # no statements then either
    record_event("ledger.assessments_posted", actor=None, metadata=first_owner)
    with django_capture_on_commit_callbacks(execute=True):
        assert restore_catchup.run() == "resumed"
    assert queued == [{"year": 2026, "month": 12}]
    assert "went out after that backup" in _told("no payment was lost")[0].body


def test_statements_that_may_have_gone_before_the_restore_wait_for_a_person(
    aw, monkeypatch, django_capture_on_commit_callbacks
):
    """#808: the month's statements went out twice."""
    from types import SimpleNamespace

    from django.db import connection

    from core import failed_work, job_health
    from core.models import FailedWork
    from ledger import statement_email, tasks

    sent, asked = [], []
    monkeypatch.setattr(
        statement_email,
        "send_monthly_statements",
        lambda **kw: sent.append(kw) or {"failed": 0, "emails": 2},
    )
    monkeypatch.setattr(
        tasks.send_statements_after_restore, "defer", lambda **kw: asked.append(kw) or 1
    )
    today = timezone.localdate()
    this = {"year": today.year, "month": today.month}
    later = {"year": today.year + 1, "month": today.month}
    period = f"{today.year}-{today.month:02d}"
    record_event("ledger.assessments_posted", actor=None, metadata={"period": period})
    tasks.send_statement_emails(**this)  # never restored
    restored.mark(_stamp())
    tasks.send_statement_emails(**this)  # held
    restored.resume()
    tasks.send_statement_emails(**this)  # posted before: the restored records know who got it
    assert (sent, asked) == ([this, this], [])
    for p in (period, f"{today.year + 1}-{today.month:02d}"):
        record_event("ledger.assessments_posted", actor=None, metadata={"period": p})
    tasks.send_statement_emails(**this)
    tasks.send_statement_emails(**later)  # began after the restore: nothing went before
    assert asked == [this] and sent[2:] == [later]

    # The next month may have been posted by hand before it, not by the daily job.
    ahead = (today.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    period = f"{ahead.year}-{ahead.month:02d}"
    record_event("ledger.assessments_posted", actor=None, metadata={"period": period})
    for by_itself in (True, False):
        monkeypatch.setattr("community.rules.rule", lambda key, by=by_itself: by)
        assert restored.may_have_gone(ahead.year, ahead.month) is not by_itself

    job = SimpleNamespace(job=SimpleNamespace(id=71))
    run = tasks.send_statements_after_restore.func
    with pytest.raises(tasks.WaitsForPerson):
        run(job, **this)
    name = "send_statements_after_restore"
    now = timezone.now()
    row = failed_work._note(
        FailedWork.Source.JOB, f"{name}:71", name, 71, [now], failed_work.JOBS[name], now
    )
    assert row.state == FailedWork.State.OPEN and row.next_try_at is None  # never by itself
    assert "Dealt with" in failed_work._step(row, failed_work.JOBS[name])
    assert "too long ago" in failed_work._step(row, failed_work.JOBS[name], runs=False)
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status) VALUES "
            "('email', 'ledger.tasks.send_statements_after_restore', "
            "'{\"year\": 2027, \"month\": 3}', 'failed') RETURNING id"
        )
        job_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO procrastinate_events (job_id, type, at) "
            "SELECT max(id), 'failed', now() FROM procrastinate_jobs"
        )
    row.ref = job_id
    assert failed_work.title(row).startswith("Monthly statements after a restore, March 2027:")
    assert name not in {p.task for p in job_health.problems()}  # it waits: no fault
    FailedWork.objects.filter(pk=row.pk).update(pressed_at=now)
    assert name in {p.task for p in job_health.problems()}  # tried and failed is one
    row.refresh_from_db()
    assert "Nothing is sent" in failed_work._step(row, failed_work.JOBS[name])
    assert run(job, **this) == 2 and sent[3:] == [this]
    FailedWork.objects.filter(pk=row.pk).update(state=FailedWork.State.CLOSED)
    assert run(job, **this) == 0 and sent[4:] == []  # another person said it was dealt with


def test_only_a_sysadmin_resumes_and_the_board_is_told_what_is_still_missing(
    client, lost_charge, django_capture_on_commit_callbacks
):
    aw = lost_charge
    with pytest.raises(PermissionDenied):
        restore_catchup.resume_by_person(aw["owner"])
    with pytest.raises(PermissionDenied):
        restore_catchup.resume_by_person(aw["board"])
    _mfa(client, aw["board"])
    assert client.post(URL, {"action": "resume_jobs"}).status_code == 403
    assert restored.holding_now()

    admin = make_member(roles=[Role.SYSADMIN])
    _mfa(client, admin)
    page = client.get(URL)
    assert page.status_code == 200
    assert "This portal was restored from the backup of" in page.content.decode()
    assert "Resume automatic jobs" in page.content.decode()
    assert "Stripe" not in page.content.decode().split('id="what-happens"')[0]
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(URL, {"action": "resume_jobs"}, follow=True)
    assert "1 online payment(s) made since the backup are still not recorded" in (
        response.content.decode()
    )
    assert not restored.holding_now()
    event = AuditEvent.objects.get(action=restored.RESUMED)
    assert event.actor == admin
    assert event.metadata["missing"] == 1 and event.metadata["by_person"] is True
    assert "After the restore" not in client.get(URL).content.decode()
    assert len(_told("Restored from a backup: automatic jobs were resumed")) == 1
    again = client.post(URL, {"action": "resume_jobs"}, follow=True).content.decode()
    assert "already running again" in again and "The board was emailed" not in again


def test_the_mark_command_takes_only_a_backup_stamp():
    from django.core.management import CommandError, call_command

    with pytest.raises(CommandError):
        call_command("mark_restored", backup="../../etc/passwd")
    assert not restored.holding_now()
    call_command("mark_restored", backup="2026-12-24T0715Z")
    mark = restored.pending_now()
    assert mark.backup == "2026-12-24T0715Z"
    assert mark.backup_at == datetime.datetime(2026, 12, 24, 7, 15, tzinfo=datetime.UTC)
    event = AuditEvent.objects.get(action=restored.MARKED)
    assert event.metadata == {"backup": "2026-12-24T0715Z"}  # nothing personal
