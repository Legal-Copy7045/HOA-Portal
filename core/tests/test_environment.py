"""The test box (D132, ENVIRONMENT=test): every guard in its place."""

from __future__ import annotations

import base64

import pytest
from django.core import mail
from django.core.mail import EmailMessage
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import environment
from core.email import EmailUnavailable, RedirectingBackend
from core.tests.ops_pages import ops_page

INBOX = "operator-inbox@example.org"


@pytest.fixture
def test_box(settings):
    settings.ENVIRONMENT = "test"
    settings.TEST_EMAIL_INBOX = INBOX
    settings.TEST_SMS_NUMBER = "+15555550142"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    return settings


def test_production_is_the_default_and_nothing_is_redirected(settings):
    assert environment.current() == "production" and not environment.is_test()
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    mail.outbox = []
    RedirectingBackend().send_messages(
        [EmailMessage("Hi", "B", "from@example.com", ["owner7@example.com"])]
    )
    assert mail.outbox[0].to == ["owner7@example.com"]


def test_a_bad_environment_value_refuses_to_start(monkeypatch):
    import importlib

    from django.core.exceptions import ImproperlyConfigured

    import core.settings.base as base

    monkeypatch.setenv("ENVIRONMENT", "staging")
    with pytest.raises(ImproperlyConfigured, match="ENVIRONMENT"):
        importlib.reload(base)
    monkeypatch.setenv("ENVIRONMENT", "production")
    importlib.reload(base)


def test_every_email_goes_to_the_test_inbox(test_box):
    mail.outbox = []
    message = EmailMessage("Hello", "Body", None, ["owner7@example.test"], cc=["co@example.test"])
    RedirectingBackend().send_messages([message])
    sent = mail.outbox[0]
    assert sent.to == [INBOX] and sent.cc == [] and sent.bcc == []
    assert "owner7@example.test" in sent.subject


def test_the_test_inbox_wins_over_the_poc_redirect(test_box):
    test_box.EMAIL_REDIRECT_ALL_TO = "elsewhere@example.org"
    mail.outbox = []
    RedirectingBackend().send_messages([EmailMessage("Hi", "B", None, ["a@example.test"])])
    assert mail.outbox[0].to == [INBOX]


def test_without_a_test_inbox_nothing_is_sent(test_box):
    test_box.TEST_EMAIL_INBOX = ""
    mail.outbox = []
    with pytest.raises(EmailUnavailable):
        RedirectingBackend().send_messages([EmailMessage("Hi", "B", None, ["a@example.test"])])
    assert (
        RedirectingBackend(fail_silently=True).send_messages(
            [EmailMessage("Hi", "B", None, ["a@example.test"])]
        )
        == 0
    )
    assert mail.outbox == []


@pytest.mark.django_db  # the test phone saved on Testers is read first (b085)
def test_texts_go_to_the_test_number_or_nowhere(test_box):
    from comms import sms

    sent = []

    class Fake(sms.SmsProvider):
        available = True
        name = "fake"

        def send(self, to, body):
            sent.append(to)
            return sms.SendResult(ok=True)

    test_box.SMS_PROVIDER = "twilio"
    original = sms.TwilioProvider
    sms.TwilioProvider = Fake
    try:
        sms.provider().send("+12155550199", "hello")
        assert sent == ["+15555550142"]
        test_box.TEST_SMS_NUMBER = ""
        assert not sms.provider().available
        with pytest.raises(sms.SmsNotConfigured):
            sms.provider().send("+12155550199", "hello")
    finally:
        sms.TwilioProvider = original


def test_push_is_off(test_box):
    from comms import push

    test_box.VAPID_PUBLIC_KEY = "pub"
    test_box.VAPID_PRIVATE_KEY = "priv"
    assert not push.configured()
    test_box.ENVIRONMENT = "production"
    assert push.configured()


@pytest.mark.django_db
def test_stripe_live_keys_are_refused_and_test_keys_allowed(test_box):
    from payments import providers

    test_box.DEPLOYMENT_STAGE = "production"
    test_box.PAYMENTS_PROVIDER = "stripe"
    test_box.PAYMENTS_LIVE_ALLOWED = True
    test_box.STRIPE_SECRET_KEY = "rk_live_" + "a" * 24
    cfg = providers.config()
    assert not cfg.available and "test box" in cfg.problem
    test_box.STRIPE_SECRET_KEY = "rk_test_" + "a" * 24
    assert providers.config().available


@pytest.mark.django_db
def test_the_keys_page_check_refuses_a_live_stripe_key_and_live_bank_feed(test_box):
    from core import credential_checks

    problems = credential_checks.validate(
        "stripe", {"STRIPE_SECRET_KEY": "rk_live_" + "b" * 24}, merged={}
    )
    assert environment.LIVE_STRIPE_REFUSED in problems
    live = base64.b64encode(b"https://bridge.simplefin.org/simplefin/claim/TESTONLY").decode()
    problems = credential_checks.validate(
        "simplefin", {"SIMPLEFIN_ACCESS_URL": live}, merged={"SIMPLEFIN_ACCESS_URL": live}
    )
    assert environment.LIVE_BANK_REFUSED in problems
    demo = base64.b64encode(b"https://beta-bridge.simplefin.org/simplefin/claim/TESTONLY").decode()
    problems = credential_checks.validate(
        "simplefin", {"SIMPLEFIN_ACCESS_URL": demo}, merged={"SIMPLEFIN_ACCESS_URL": demo}
    )
    assert environment.LIVE_BANK_REFUSED not in problems


@pytest.mark.django_db
def test_live_bank_feeds_are_refused(test_box):
    """Only the SimpleFIN demo bridge (D123, D132): the live bridge is not a
    host the feed may reach on the test box, and any other provider is refused."""
    from ledger.bankfeeds import simplefin

    assert simplefin.allowed_hosts() == (environment.SIMPLEFIN_DEMO_BRIDGE,)
    assert environment.bank_environment_allowed(environment.SIMPLEFIN_DEMO_BRIDGE)
    assert not environment.bank_environment_allowed("bridge.simplefin.org")
    assert not environment.bank_environment_allowed("api.teller.io")
    with pytest.raises(simplefin.SimpleFINError):
        simplefin.parse_access_url("https://u:p@bridge.simplefin.org/simplefin")
    simplefin.parse_access_url("https://u:p@beta-bridge.simplefin.org/simplefin")


@pytest.mark.parametrize("job", [j.name for j in environment.PEOPLE_FACING_JOBS])
@pytest.mark.django_db
def test_people_facing_jobs_are_paused_unless_run_by_hand(test_box, job, monkeypatch):
    from django.utils.module_loading import import_string

    spec = environment.JOBS_BY_NAME[job]
    task = import_string(spec.path)
    kwargs = {"year": 2026, "month": 1} if job == "send_statement_emails" else {"timestamp": 0}
    # Paused: returns at once (nothing below it is reached).
    assert task(**kwargs) == 0
    # By hand: the pause is lifted for this job alone.
    with environment.by_hand(job):
        assert not environment.paused(job)
        other = next(j.name for j in environment.PEOPLE_FACING_JOBS if j.name != job)
        assert environment.paused(other)


@pytest.mark.django_db
def test_jobs_run_normally_in_production(settings):
    assert not any(environment.paused(j.name) for j in environment.PEOPLE_FACING_JOBS)


@pytest.mark.django_db
def test_jobs_wait_in_production_right_after_a_restore_from_a_backup(settings):
    """core/restored.py: until the payments made since the backup are known."""
    from core import restored

    restored.mark("2026-12-24T0715Z")
    assert all(environment.paused(j.name) for j in environment.PEOPLE_FACING_JOBS)
    restored.resume()
    assert not any(environment.paused(j.name) for j in environment.PEOPLE_FACING_JOBS)


@pytest.mark.django_db
def test_a_sysadmin_runs_a_paused_job_by_hand_from_server_tasks(client, test_box, monkeypatch):
    from audit.models import AuditEvent
    from core import tasks

    queued = []
    monkeypatch.setattr(tasks.run_paused_job, "defer", lambda **kw: queued.append(kw))
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    page = ops_page(client, "server_tasks").content.decode()
    assert 'data-testid="paused-jobs"' in page and "Weekly digest emails" in page
    response = client.post(reverse("paused_job_run"), {"job": "weekly_digest"})
    assert response.status_code == 302 and queued == [{"name": "weekly_digest"}]
    assert AuditEvent.objects.filter(action="system.paused_job_run").exists()
    client.post(reverse("paused_job_run"), {"job": "monthly_assessments"})
    assert len(queued) == 1


@pytest.mark.django_db
def test_paused_jobs_are_for_sysadmins_on_the_test_box_only(client, test_box, settings):
    board = make_member(board=True)
    client.force_login(board)
    assert client.post(reverse("paused_job_run"), {"job": "autopay"}).status_code == 403
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    settings.ENVIRONMENT = "production"
    assert client.post(reverse("paused_job_run"), {"job": "autopay"}).status_code == 404


@pytest.mark.django_db
def test_the_worker_runs_a_job_by_hand_with_the_pause_lifted(test_box, monkeypatch):
    from comms import notify

    calls = []
    monkeypatch.setattr(notify, "send_digests", lambda **kw: calls.append(1) or 3)
    assert environment.run_job_now("weekly_digest") == 3 and calls == [1]


@pytest.mark.django_db
def test_the_banner_is_on_every_page_signed_in_or_not(client, test_box):
    page = client.get(reverse("account_login")).content.decode()
    assert environment.BANNER_TEXT in page and "<title>TEST" in page
    client.force_login(make_member())
    assert environment.BANNER_TEXT in client.get(reverse("home"), follow=True).content.decode()


@pytest.mark.django_db
def test_no_banner_in_production(client):
    assert environment.BANNER_TEXT not in client.get(reverse("account_login")).content.decode()


@pytest.mark.django_db
def test_system_status_shows_the_environment(client, test_box):
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="environment"' in page and "Test box" in page and INBOX in page
    assert "Weekly digest emails" in page


@pytest.mark.django_db  # the summary reads the test phone (b085)
def test_the_development_site_is_not_called_production(settings, monkeypatch):
    """Owner 2026-12-02: the dev site (demo data, mail to testers) said
    "Production (the live portal)" on System status."""
    from comms import testmail
    from core import environment

    settings.ENVIRONMENT = "production"
    monkeypatch.setattr(testmail, "active", lambda: True)
    s = environment.summary()
    assert s["dev"] and s["label"] == "Development site" and not s["test"]
    monkeypatch.setattr(testmail, "active", lambda: False)
    s = environment.summary()
    assert not s["dev"] and s["label"] == "Production"
    settings.ENVIRONMENT = "test"
    assert environment.summary()["label"] == "Test box"
