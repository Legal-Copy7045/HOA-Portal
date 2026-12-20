"""The email usage counter (0.87.0, every provider): counts per day and month
in the community's time zone (midnight, month end), the limits and the
provider defaults, the once-per-period warning at 80% and 100% (the board
emailed, sysadmins' My items), sending never stopped or delayed, the limits
set by a board member or a sysadmin only (audited), and no personal data."""

from __future__ import annotations

import datetime
import json
import zoneinfo

import pytest
from django.core import mail
from django.core.mail import send_mail
from django.urls import reverse

from audit.models import AuditEvent
from comms import usage
from comms.models import EmailProviderState, EmailUsageNotice, OutgoingEmail
from community import site_time
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

NY = zoneinfo.ZoneInfo("America/New_York")


@pytest.fixture
def new_york(monkeypatch):
    monkeypatch.setattr(site_time, "zone", lambda: NY)
    return NY


def _sent(at, recipients=1, provider="smtp2go", n=[0]):  # noqa: B006 - a counter on purpose
    n[0] += 1
    with system_access("test"):
        return OutgoingEmail.objects.create(
            ref=f"usage-{n[0]}",
            provider=provider,
            mail_kind="notice",
            recipients=recipients,
            sent_at=at,
        )


def _local(y, m, d, h=12, minute=0):
    return datetime.datetime(y, m, d, h, minute, tzinfo=NY)


def test_counts_follow_the_communitys_midnight_and_month_end(new_york):
    _sent(_local(2026, 11, 30, 23, 59))  # last minute of November, New York
    _sent(_local(2026, 12, 1, 0, 0), recipients=3)  # first minute of December
    _sent(_local(2026, 12, 1, 23, 59))
    _sent(_local(2026, 12, 2, 0, 1))
    _sent(_local(2026, 12, 1, 9), provider="held")  # the message hold kept it: not sent
    now = _local(2026, 12, 1, 18)
    assert usage.counts(now) == {"today": 4, "month": 5}  # the month includes Dec 2
    assert usage.counts(_local(2026, 11, 30, 23, 59)) == {"today": 1, "month": 1}
    # 04:30 UTC on Dec 1 is still Nov 30 in New York.
    utc = datetime.datetime(2026, 12, 1, 4, 30, tzinfo=datetime.UTC)
    assert usage.counts(utc) == {"today": 1, "month": 1}
    assert usage.counts(_local(2026, 12, 2, 8)) == {"today": 1, "month": 5}


def test_provider_defaults_and_the_rules(settings):
    from community import services
    from core.policy import SYSTEM

    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = "api-TESTONLY0123456789ABCDEFnotreal"  # nosec B105
    assert usage.limits() == {
        "daily": 200, "daily_from": "provider", "monthly": 1000, "monthly_from": "provider"
    }  # fmt: skip
    settings.EMAIL_PROVIDER = "smtp"
    assert usage.limits()["daily"] is None and usage.limits()["monthly"] is None
    settings.EMAIL_PROVIDER = "ses"
    assert usage.limits()["daily"] is None  # quota not read yet
    state = EmailProviderState.get()
    state.ses_daily_quota = 50000
    state.save()
    assert usage.limits()["daily"] == 50000 and usage.limits()["monthly"] is None
    services.set_email_limits(
        values={usage.DAILY_RULE: "300", usage.MONTHLY_RULE: "5000"}, actor=SYSTEM
    )
    assert usage.limits() == {
        "daily": 300, "daily_from": "rule", "monthly": 5000, "monthly_from": "rule"
    }  # fmt: skip


@pytest.fixture
def board(settings):
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = "api-TESTONLY0123456789ABCDEFnotreal"  # nosec B105
    return [make_member(board=True), make_member(board=True)]


def test_the_board_is_told_once_per_period_at_80_and_again_at_100(
    new_york, board, django_capture_on_commit_callbacks
):
    now = _local(2026, 12, 8, 10)
    _sent(now - datetime.timedelta(hours=1), recipients=159)
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        assert usage.check(now) == []  # 159 of 200: under 80%
    _sent(now, recipients=1)
    with django_capture_on_commit_callbacks(execute=True):
        (notice,) = usage.check(now)
    assert (notice.period, notice.percent, notice.count, notice.limit) == ("day", 80, 160, 200)
    told = [m for m in mail.outbox if "80% of the daily limit" in m.subject]
    assert {a for m in told for a in m.to} == {u.email for u in board}
    assert "Nothing has been stopped or delayed" in told[0].body
    # Again in the same day: not told twice.
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        assert usage.check(now + datetime.timedelta(minutes=5)) == []
    assert mail.outbox == []
    # At 100%: told once more.
    _sent(now, recipients=40)
    with django_capture_on_commit_callbacks(execute=True):
        (notice,) = usage.check(now)
    assert notice.percent == 100 and any("100%" in m.subject for m in mail.outbox)
    # The next day starts afresh.
    assert usage.check(_local(2026, 12, 9, 9)) == []
    audit = AuditEvent.objects.filter(action="comms.email_usage_warned")
    assert audit.count() == 2
    for row in audit:
        assert set(row.metadata) == {"period", "percent", "count", "limit", "provider"}


def test_a_jump_straight_past_100_tells_once_and_settles_80(new_york, board):
    now = _local(2026, 12, 8, 10)
    _sent(now, recipients=250)
    made = usage.check(now)
    assert [(n.period, n.percent) for n in made] == [("day", 100)]
    days = EmailUsageNotice.objects.filter(period="day").values_list("percent", flat=True)
    assert sorted(days) == [80, 100]
    assert usage.check(now) == []


def test_the_month_limit_counts_the_calendar_month(new_york, board):
    from community import services
    from core.policy import SYSTEM

    services.set_email_limits(values={usage.DAILY_RULE: "100000"}, actor=SYSTEM)
    _sent(_local(2026, 11, 30, 23), recipients=900)  # November
    _sent(_local(2026, 12, 3), recipients=150)
    _sent(_local(2026, 12, 8), recipients=150)
    assert usage.check(_local(2026, 12, 8, 13)) == []  # 300 of 1,000 this month
    _sent(_local(2026, 12, 8, 14), recipients=100)
    _sent(_local(2026, 12, 7, 14), recipients=100)
    _sent(_local(2026, 12, 6, 14), recipients=100)
    _sent(_local(2026, 12, 5, 14), recipients=100)
    _sent(_local(2026, 12, 4, 14), recipients=100)
    made = usage.check(_local(2026, 12, 8, 15))
    assert [(n.period, n.percent, n.count) for n in made] == [("month", 80, 800)]


def test_no_limit_means_no_warning(new_york, settings):
    settings.EMAIL_PROVIDER = "smtp"
    _sent(_local(2026, 12, 8, 9), recipients=10_000)
    assert usage.check(_local(2026, 12, 8, 10)) == []
    assert usage.overview(_local(2026, 12, 8, 10))["daily_limit"] is None


def test_sending_never_waits_for_or_reads_the_counter(board, settings, monkeypatch):
    """Over the limit, email still goes: sending never calls the counter."""
    from django.core.mail import get_connection

    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

    def boom(*a, **k):
        raise AssertionError("sending read the usage counter")

    monkeypatch.setattr(usage, "check", boom)
    monkeypatch.setattr(usage, "counts", boom)
    mail.outbox = []
    connection = get_connection("core.email.RedirectingBackend")
    assert send_mail("S", "B", None, ["someone@example.com"], connection=connection) == 1


def test_sysadmins_see_a_failing_email_usage_check_while_it_lasts(new_york, board, client):
    """A sysadmin has no My items: the warning is the health check "Email
    usage" on their dashboard and System status."""
    from django.utils import timezone

    from core import dashboard

    now = timezone.now()
    ok, detail = usage.health(now)
    assert ok and "today 0 of 200 (0%)" in detail
    _sent(now, recipients=170)
    ok, detail = usage.health(now)
    assert not ok and "today 170 of 200 (85%)" in detail and "Nothing is stopped" in detail
    admin = make_member(roles=[Role.SYSADMIN])
    client.force_login(admin)
    panel = dashboard.system_panel()
    (row,) = [(r, a) for r, a in panel["failing"] if r.key == "email_usage"]
    assert row[1]["url"].endswith("#email")
    page = client.get(reverse("home")).content.decode()
    assert "Email usage" in page


def test_no_limit_hides_the_check(settings):
    settings.EMAIL_PROVIDER = "smtp"
    assert usage.health() is None


def test_the_poll_task_runs_the_check_with_any_provider(new_york, board, settings):
    from comms.tasks import poll_email_activity

    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = ""  # no reports to read; the counter still runs
    from django.utils import timezone

    _sent(timezone.now(), recipients=190)
    assert poll_email_activity(0) == {"state": "off"}
    assert EmailUsageNotice.objects.filter(percent=80).exists()


# --- Setting the limits ------------------------------------------------------------------


@pytest.mark.parametrize("who", ["board", "sysadmin"])
def test_a_board_member_or_a_sysadmin_sets_the_limits_audited(client, who):
    from community.rules import rule

    user = make_member(board=True) if who == "board" else make_member(roles=[Role.SYSADMIN])
    client.force_login(user)  # not an elevated action: no fresh check asked
    response = client.post(reverse("email_limits"), {"daily": "250", "monthly": "4000"})
    assert response.status_code == 302
    assert rule(usage.DAILY_RULE) == 250 and rule(usage.MONTHLY_RULE) == 4000
    changed = AuditEvent.objects.filter(action="community.rule_changed", actor=user)
    assert {e.metadata["key"] for e in changed} == {usage.DAILY_RULE, usage.MONTHLY_RULE}


@pytest.mark.parametrize("role", ["owner", "manager", "auditor", "arc"])
def test_everyone_else_is_refused_and_nothing_changes(client, role):
    from community.rules import rule

    makers = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "arc": lambda: make_member(roles=[Role.ARC_REVIEWER]),
    }
    client.force_login(makers[role]())
    assert client.post(reverse("email_limits"), {"daily": "1", "monthly": "1"}).status_code == 403
    assert rule(usage.DAILY_RULE) == 0
    assert not AuditEvent.objects.filter(action="community.rule_changed").exists()


def test_bad_values_are_refused_in_plain_words(client):
    from community.rules import rule

    client.force_login(make_member(roles=[Role.SYSADMIN]))
    response = client.post(reverse("email_limits"), {"daily": "lots", "monthly": "5"}, follow=True)
    assert "whole number" in response.content.decode()
    assert rule(usage.DAILY_RULE) == 0
    assert client.get(reverse("email_limits")).status_code == 405


def test_system_status_shows_today_and_this_month_against_the_limits(client, board):
    from django.utils import timezone

    _sent(timezone.now(), recipients=170)
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    card = page.split('id="email"', 1)[1].split("</details>", 1)[0]
    assert "Sent today (each recipient counts)" in card
    today = card.split('data-testid="email-usage-today">', 1)[1].split("</dd>", 1)[0]
    assert "170 of 200 (85%)" in today and "Near the limit" in today
    month = card.split('data-testid="email-usage-month">', 1)[1].split("</dd>", 1)[0]
    assert "of 1000" in month
    assert 'data-testid="email-limits-form"' in card


def test_no_personal_data_in_notices_audit_or_items(new_york, board):
    from django.utils import timezone

    now = timezone.now()
    with system_access("test"):
        OutgoingEmail.objects.create(
            ref="pd-1", provider="smtp2go", mail_kind="notice", recipients=200, sent_at=now
        )
    usage.check(now)
    for notice in EmailUsageNotice.objects.all():
        assert "@" not in json.dumps({f.name: str(getattr(notice, f.name))
                                      for f in notice._meta.fields})  # fmt: skip
    for row in AuditEvent.objects.filter(action="comms.email_usage_warned"):
        assert "@" not in json.dumps(row.metadata)


def test_the_limits_are_on_the_setup_wizards_server_warnings_step(client):
    client.force_login(make_member(board=True))
    page = client.get(reverse("setup_step", args=["monitoring"])).content.decode()
    assert "Warn the board when a day&#x27;s email reaches this limit" in page
    assert "Warn the board when a month&#x27;s email reaches this limit" in page
