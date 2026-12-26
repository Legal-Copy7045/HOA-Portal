"""Automatic monthly posting on Owner accounts, and its safety net (D48).

The card shows the status instead of the month picker while ``dues.auto_post``
is on; a missed month shows a warning with the button, a My items entry, a
failing health check and one email to the board a month."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import health, my_items
from core.policy import SYSTEM
from ledger import autopost, go_live
from ledger import services as ledger
from ledger.models import AssessmentPostingCheck, LedgerEntry
from ledger.tasks import monthly_assessments

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    return _world()


def _world():
    board = make_member(board=True, lots=[LotFactory()])
    community.set_rule(
        key="dues.monthly_cents", value="7500", citation="Declaration §7.2 (demo)", actor=board
    )
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
    }


def _auto(w, on=True):
    community.set_rule(
        key="dues.auto_post",
        value="true" if on else "false",
        citation="Board resolution 2026-04 (demo)",
        actor=w["board"],
    )


def _card(client, user):
    client.force_login(user)
    page = client.get(reverse("ledger_home")).content.decode()
    return page.split('id="post-monthly"')[1].split("</section>")[0]


def _this_month():
    return timezone.localdate().replace(day=1)


def _post_this_month():
    m = _this_month()
    ledger.post_monthly_assessments(year=m.year, month=m.month, actor=SYSTEM)


@pytest.fixture
def after_the_run():
    """Past the 1st's run (AUTO_POST_DEADLINE_HOUR) this month. Before it, on the
    1st itself, a month not yet posted is not missed
    (test_not_missed_on_the_1st_before_the_run)."""
    now = timezone.localtime()
    first = datetime.datetime.combine(
        now.date().replace(day=1), datetime.time(ledger.AUTO_POST_DEADLINE_HOUR + 3), now.tzinfo
    )
    with time_machine.travel(max(now, first), tick=True):
        yield


def _missed_items(user):
    return [i for i in my_items.items_for(user) if "wasn't posted automatically" in i.title]


def _check():
    return {r.key: r for r in health.run_checks()}.get("assessment_posting")


# --- The card ------------------------------------------------------------------------------


def test_off_shows_the_picker_button_and_the_hint(client, w):
    _auto(w, on=False)
    card = _card(client, w["board"])
    assert '<select id="dperiod"' in card and "Post to every home" in card
    assert "Or switch on automatic posting" in card
    assert _check() is None  # no health check while it is off


def test_on_from_the_start_but_only_once_the_first_charge_date_is_recorded(client, w):
    """D-SIMPLER: a default never charges anybody before the board said from when."""
    assert not autopost.on()
    assert monthly_assessments(timestamp=0) == 0
    assert not LedgerEntry.objects.unscoped("t").filter(kind="assessment").exists()
    assert "the portal posts by itself on the 1st" in _card(client, w["board"])
    assert _check() is None
    community.set_rule(
        key=go_live.FIRST_CHARGE_RULE,
        value=f"{_this_month():%Y-%m-%d}",
        citation="Test",
        actor=w["board"],
    )
    assert autopost.on()
    assert monthly_assessments(timestamp=0) == 2


@pytest.mark.usefixtures("after_the_run")
def test_the_daily_check_charges_nobody_before_there_is_a_first_charge_date(client, w):
    """The morning check makes up a lost run. A default alone lost none."""
    assert autopost.catch_up() == 0
    assert not LedgerEntry.objects.unscoped("t").filter(kind="assessment").exists()
    assert not _missed_items(w["board"])


def test_on_shows_status_instead_of_the_button(client, w):
    _auto(w)
    _post_this_month()
    card = _card(client, w["board"])
    assert '<select id="dperiod"' not in card and "Post to every home" not in card
    assert "Posted automatically on the 1st of each month" in card
    assert "Community settings → change" in card
    month = _this_month()
    nxt = (month + datetime.timedelta(days=32)).replace(day=1)
    assert f"{month:%B %Y} was posted on {timezone.localdate():%b %-d, %Y} to 2 homes." in card
    assert f"Next: {nxt:%B %Y} on {nxt:%b %-d, %Y}." in card
    assert 'data-testid="auto-post-missed"' not in card


def test_manager_sees_status_without_the_settings_link(client, w):
    _auto(w)
    _post_this_month()
    card = _card(client, w["manager"])
    assert "Posted automatically" in card and "Community settings → change" not in card


def test_on_but_missed_shows_the_warning_and_a_button_for_this_month(client, w, after_the_run):
    _auto(w)
    card = _card(client, w["board"])
    month = _this_month()
    assert f"{month:%B} hasn't been posted yet" in card
    assert f'name="period" value="{month:%Y-%m}"' in card
    assert f"Post {month:%B %Y} to every home" in card
    client.post(reverse("ledger_home"), {"period": f"{month:%Y-%m}"})
    assert 'data-testid="auto-post-missed"' not in _card(client, w["board"])


# --- The safety net ------------------------------------------------------------------------


def test_not_missed_on_the_1st_before_the_run():
    now = timezone.localtime()
    first = now.date().replace(day=1)
    before = datetime.datetime.combine(
        first, datetime.time(ledger.AUTO_POST_DEADLINE_HOUR - 1), now.tzinfo
    )
    with time_machine.travel(before, tick=False):
        w = _world()
        _auto(w)
        assert autopost.missed() is None and autopost.check_and_alert() is False
        assert not mail.outbox and not _missed_items(w["board"])
    after = datetime.datetime.combine(
        first, datetime.time(ledger.AUTO_POST_DEADLINE_HOUR), now.tzinfo
    )
    with time_machine.travel(after, tick=False):
        assert autopost.missed() is not None  # the same month, once the run is due


def test_missed_month_emails_once_and_shows_everywhere(
    w, django_capture_on_commit_callbacks, after_the_run
):
    _auto(w)
    with django_capture_on_commit_callbacks(execute=True):
        assert autopost.check_and_alert() is True
    assert len(mail.outbox) == 2  # both board members, one email each
    message = mail.outbox[0]
    assert "wasn't posted automatically" in message.subject
    assert reverse("ledger_home") + "#post-monthly" in message.body
    assert {m.to[0] for m in mail.outbox} == {w["board"].email, w["board2"].email}
    assert _missed_items(w["board"]) and _missed_items(w["manager"])
    assert not _missed_items(w["owner"])
    assert _missed_items(w["board"])[0].action_label == "Post it now"
    assert _check().ok is False
    # The next day: no second email, the item stays. On a month's last day
    # "tomorrow" is a new month (another missed month), so stay in this one.
    now = timezone.now()
    tomorrow = now + datetime.timedelta(days=1)
    if timezone.localdate(tomorrow).month != timezone.localdate(now).month:
        tomorrow = now + datetime.timedelta(minutes=1)
    with django_capture_on_commit_callbacks(execute=True):
        assert autopost.check_and_alert(now=tomorrow) is False
    assert len(mail.outbox) == 2
    assert _missed_items(w["board"])


def test_posting_clears_the_item_and_the_health_check(w, django_capture_on_commit_callbacks):
    _auto(w)
    with django_capture_on_commit_callbacks(execute=True):
        autopost.check_and_alert()
    _post_this_month()
    assert not _missed_items(w["board"])
    assert _check().ok is True
    with django_capture_on_commit_callbacks(execute=True):
        assert autopost.check_and_alert() is False


def test_off_means_no_alert(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        assert autopost.check_and_alert() is False
    assert not mail.outbox and not _missed_items(w["board"])


def test_task_records_why_it_failed_without_personal_data(w, django_capture_on_commit_callbacks):
    _auto(w)
    community.set_rule(
        key="dues.monthly_cents",
        value="",
        citation="",
        actor=SYSTEM,  # 0.115.0: a person changes the amount only by restating a budget
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert monthly_assessments(0) == 0
    row = AssessmentPostingCheck.objects.get(period=f"{_this_month():%Y-%m}")
    assert row.reason == "no_amount" and row.failed_at is not None
    # Only a period, a reason code and times are kept.
    assert {f.name for f in AssessmentPostingCheck._meta.fields} == {
        "period",
        "reason",
        "failed_at",
        "emailed_at",
    }
    assert "Reason: no monthly amount is set" in mail.outbox[0].body
    assert "no monthly amount" in _check().detail.lower()


def test_task_posts_and_sends_nothing_when_it_works(w, django_capture_on_commit_callbacks):
    _auto(w)
    with django_capture_on_commit_callbacks(execute=True):
        assert monthly_assessments(0) == 2
    assert not mail.outbox
    assert not AssessmentPostingCheck.objects.exists()
