"""The first monthly charge goes out, and the board hears when it doesn't
(D-GOLIVE-FIXES, go-live rehearsal 2026-12-25): the month offered on Owner
accounts, automatic posting with the first charge date, a missed month with
automatic posting off, and what the board still has to do before the day."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import GoverningRule, Role
from community.rules import rule
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.policy import SYSTEM
from ledger import autopost, go_live, services
from ledger import tasks as ledger_tasks
from ledger.models import LedgerEntry

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2027-02 (test)"


def _rule(key, value, actor=SYSTEM, citation=CITE):
    return community.set_rule(key=key, value=value, citation=citation, actor=actor)


def _on(year, month, day, hour=9):
    zone = timezone.get_current_timezone()
    return time_machine.travel(datetime.datetime(year, month, day, hour, tzinfo=zone), tick=True)


@pytest.fixture
def w():
    with _on(2027, 1, 5):  # seated before the spring these tests travel to, whenever they run
        board = make_member(board=True, email="board.a@example.com")
    for n in (1, 2):
        make_member(lots=[LotFactory(number=n)], since=datetime.date(2025, 1, 1))
    _rule("dues.monthly_cents", "4000")
    return {"board": board, "manager": make_member(roles=[Role.MANAGER])}


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""


def _offered(client, user):
    client.force_login(user)
    return client.get(reverse("ledger_home")).context["default_period"]


def _items(user, words):
    return [i for i in my_items.items_for(user) if words in i.title]


# --- 1. The month offered ------------------------------------------------------------------


def test_the_missed_first_month_is_offered_never_the_next(client, w):
    _rule("dues.auto_post", "false")
    _rule("golive.first_charge_on", "2027-04-01")
    with _on(2027, 4, 3):
        assert _offered(client, w["board"]) == "2027-04"
        services.post_monthly_assessments(year=2027, month=4, actor=w["board"])
        assert _offered(client, w["board"]) == "2027-05"


def test_a_missed_month_after_earlier_ones_is_offered_without_a_first_charge_date(client, w):
    with _on(2027, 4, 20):
        services.post_monthly_assessments(year=2027, month=4, actor=w["board"])
    with _on(2027, 5, 20):
        assert _offered(client, w["board"]) == "2027-05"


def test_a_portal_that_never_posted_is_offered_next_month_as_before(client, w):
    with _on(2027, 5, 20):
        assert _offered(client, w["board"]) == "2027-06"


def test_before_the_first_charge_its_own_month_is_offered(client, w):
    _rule("dues.auto_post", "false")
    _rule("golive.first_charge_on", "2027-04-01")
    with _on(2027, 3, 10):
        assert _offered(client, w["board"]) == "2027-04"


# --- 2. Automatic posting comes on with the date -------------------------------------------


def test_the_first_charge_date_turns_automatic_posting_on(w):
    row = _rule("golive.first_charge_on", "2027-04-01", actor=w["board"])
    assert row.auto_post_note == community.AUTO_POST_ON and rule("dues.auto_post") is True
    assert GoverningRule.objects.get(key="dues.auto_post").citation == CITE
    with _on(2027, 4, 1, 6):
        assert ledger_tasks.monthly_assessments(timestamp=0) == 2
        assert autopost.missed() is None


def test_the_first_charge_date_is_the_next_automatic_posting(client, w):
    _rule("golive.first_charge_on", "2027-04-01")
    with _on(2027, 1, 20):
        client.force_login(w["board"])
        page = client.get(reverse("ledger_home")).content.decode()
        assert "Next: April 2027 on Apr 1, 2027." in page and "Next: February" not in page


def test_a_recorded_no_stays_no(w):
    _rule("dues.auto_post", "false")
    row = _rule("golive.first_charge_on", "2027-04-01", actor=w["board"])
    assert not hasattr(row, "auto_post_note") and rule("dues.auto_post") is False


def test_clearing_the_date_turns_nothing_on(w):
    _rule("golive.first_charge_on", "")
    assert not GoverningRule.objects.filter(key="dues.auto_post").exists()


def test_clearing_the_date_again_turns_posting_off_until_a_new_one(client, w):
    """Go-live is put off: only the date held the posting back."""
    _rule("golive.first_charge_on", "2027-04-01")
    client.force_login(w["board"])
    data = {"key": "golive.first_charge_on", "value": "", "citation": "", "notes": ""}
    page = client.post(reverse("community_rule_save"), data, follow=True).content.decode()
    assert "is off again, so nobody is charged" in page
    with _on(2027, 4, 1, 6):
        assert ledger_tasks.monthly_assessments(timestamp=0) == 0
    row = _rule("golive.first_charge_on", "2027-06-01")
    assert row.auto_post_note == community.AUTO_POST_ON and rule("dues.auto_post") is True


@pytest.mark.parametrize(
    "why", ["own choice", "same resolution", "chosen since", "already charging"]
)
def test_clearing_the_date_leaves_the_boards_own_posting_on_and_says_so(w, why):
    if why == "own choice":
        _rule("dues.auto_post", "true", citation="Board resolution 2026-11 (test)")
    if why == "same resolution":
        _rule("dues.auto_post", "true")
    _rule("golive.first_charge_on", "2027-04-01")
    if why == "chosen since":
        _rule("dues.auto_post", "true")
    if why == "already charging":
        with _on(2027, 4, 1):
            services.post_monthly_assessments(year=2027, month=4, actor=w["board"])
    row = _rule("golive.first_charge_on", "")
    assert row.auto_post_note == community.AUTO_POST_STAYS and rule("dues.auto_post") is True


def test_clearing_the_date_on_the_live_portal_says_that_posting_waits(w, monkeypatch):
    """#822: it still said that every home is charged on the next 1st."""
    monkeypatch.setattr("comms.mailhold.applies", lambda: True)
    _rule("dues.auto_post", "true", citation="Board resolution 2026-11 (test)")
    _rule("golive.first_charge_on", "2027-04-01")
    row = _rule("golive.first_charge_on", "")
    assert row.auto_post_note == community.AUTO_POST_WAITS and rule("dues.auto_post") is True


def test_a_month_whose_books_are_closed_is_not_asked_for(w, monkeypatch):
    """#822: it can't be posted any more, but My items kept asking for it."""
    monkeypatch.setattr("comms.mailhold.applies", lambda: True)
    _rule("dues.auto_post", "true")
    _rule("golive.first_charge_on", "2027-04-01")
    may = datetime.date(2027, 5, 20)
    assert go_live.skipped_month(may) == datetime.date(2027, 4, 1)
    monkeypatch.setattr("ledger.books.periods.is_closed", lambda day: day.month == 4)
    assert go_live.skipped_month(may) is None


def test_a_date_saved_after_the_1st_of_its_own_month_posts_on_its_day(w):
    with _on(2027, 4, 5):
        _rule("golive.first_charge_on", "2027-04-15")
    with _on(2027, 4, 6):
        assert autopost.catch_up() == 0 and autopost.missed() is None
        assert autopost.check_and_alert() is False
    with _on(2027, 4, 15):
        assert autopost.missed() is None
        assert autopost.catch_up() == 2


def test_a_try_that_fails_on_a_late_first_day_is_told_the_same_day(
    w, django_capture_on_commit_callbacks
):
    """The last day of a month: tomorrow is another month, so it is told today."""
    _rule("dues.monthly_cents", "")
    with _on(2027, 4, 5):
        _rule("golive.first_charge_on", "2027-04-30")
    with _on(2027, 4, 30, 6):
        assert autopost.missed() is None  # not tried yet
    with _on(2027, 4, 30, 8):
        with django_capture_on_commit_callbacks(execute=True):
            assert ledger_tasks.monthly_assessments_check(timestamp=0) is True
        assert autopost.missed()["reason"] == "no_amount"
    (message,) = mail.outbox
    assert "April" in message.subject and "automatically on April 30, but" in message.body


def test_the_1st_saved_minutes_after_its_run_still_posts_that_day(w):
    with _on(2027, 4, 1, 5) as clock:
        clock.shift(datetime.timedelta(minutes=40))
        _rule("golive.first_charge_on", "2027-04-01")
    with _on(2027, 4, 1, 8):
        assert autopost.catch_up() == 2


@pytest.mark.parametrize(
    "day,hour,due", [(6, 9, 15), (15, 6, 15), (15, 9, 16), (16, 6, 16), (16, 9, 17)]
)
def test_the_next_posting_shown_counts_the_time_of_the_daily_check(w, day, hour, due):
    with _on(2027, 4, 5):
        _rule("golive.first_charge_on", "2027-04-15")
    with _on(2027, 4, day, hour):
        assert autopost.next_run(services.auto_post_status(timezone.now())) == datetime.date(
            2027, 4, due
        )


def test_the_daily_checks_time_is_the_schedules():
    from pathlib import Path

    at = autopost.daily_check()
    source = Path(ledger_tasks.__file__).read_text()
    assert f'"{at.minute} {at.hour} * * *")' in source.split("def monthly_assessments_check")[0]
    run = go_live.monthly_run(datetime.date(2027, 4, 1))
    assert f'"{run.minute} {run.hour} 1 * *")' in source.split("def monthly_assessments(")[0]


def test_a_date_moved_into_this_month_never_posts_before_its_day(client, w):
    """Automatic posting was on already, with a later first charge."""
    with _on(2027, 3, 1):
        _rule("golive.first_charge_on", "2027-05-01")
    with _on(2027, 4, 5):
        _rule("golive.first_charge_on", "2027-04-15")
        client.force_login(w["board"])
        page = client.get(reverse("ledger_home")).content.decode()
        assert "Next: April 2027 on Apr 15, 2027." in page
    with _on(2027, 4, 6):
        assert autopost.catch_up() == 0 and autopost.missed() is None
    with _on(2027, 4, 15):
        assert autopost.catch_up() == 2


def test_a_first_charge_on_the_1st_saved_days_later_posts_at_the_next_check(client, w):
    with _on(2027, 4, 3):
        _rule("golive.first_charge_on", "2027-04-01")
        client.force_login(w["board"])
        page = client.get(reverse("ledger_home")).content.decode()
        assert "on Apr 4, 2027." in page
    with _on(2027, 4, 4):
        assert autopost.catch_up() == 2 and autopost.missed() is None


def test_a_run_that_failed_on_the_1st_is_told_before_a_first_charge_later_in_the_month(w):
    with _on(2027, 3, 1):
        _rule("golive.first_charge_on", "2027-04-15")
    with _on(2027, 4, 2):
        assert autopost.missed() is not None


def test_saving_the_date_says_that_posting_is_on(client, w):
    client.force_login(w["board"])
    data = {"key": "golive.first_charge_on", "value": "2027-04-01", "citation": CITE, "notes": ""}
    page = client.post(reverse("community_rule_save"), data, follow=True).content.decode()
    assert "Automatic monthly posting is on too" in page
    page = client.post(reverse("community_rule_save"), data, follow=True).content.decode()
    assert "Automatic monthly posting is on too" not in page


# --- 2. A missed month with automatic posting off ------------------------------------------


def test_a_month_nobody_posted_is_told_with_automatic_posting_off(
    client, w, django_capture_on_commit_callbacks
):
    _rule("dues.auto_post", "false")
    _rule("golive.first_charge_on", "2027-04-01")
    with _on(2027, 4, 1):
        assert autopost.missed() is None  # the board has the 1st to post by hand
    with _on(2027, 4, 2):
        with django_capture_on_commit_callbacks(execute=True):
            assert autopost.check_and_alert() is True
        assert autopost.check_and_alert() is False  # once a month
        (message,) = mail.outbox
        assert "isn't posted yet" in message.subject
        assert "Automatic posting is off" in message.body
        (item,) = _items(w["board"], "isn't posted yet")
        assert item.action_url.endswith(autopost.POST_ANCHOR)
        assert autopost.health() is None  # a board's own choice is no fault of the server
        services.post_monthly_assessments(year=2027, month=4, actor=w["board"])
        assert autopost.missed() is None and not _items(w["board"], "isn't posted yet")


def test_nothing_is_told_without_a_first_charge_date_or_before_it(w):
    with _on(2027, 4, 5):
        assert autopost.missed() is None
        _rule("dues.auto_post", "false")
        _rule("golive.first_charge_on", "2027-05-01")
        assert autopost.missed() is None and autopost.check_and_alert() is False
    assert not mail.outbox and not LedgerEntry.objects.unscoped("t").exists()


# --- 4. Before the day: mail still held, posting never decided -----------------------------


def test_the_board_is_told_that_mail_is_still_held(production, w):
    _rule("golive.first_charge_on", "2027-04-01")
    words = "owners get no statements yet"
    with _on(2027, 3, 17):
        assert not _items(w["board"], words)
    with _on(2027, 3, 18):
        (item,) = _items(w["board"], words)
        assert item.action_url == reverse("mail_hold_open") and "April 1, 2027" in item.detail
        assert not _items(w["manager"], words)
    with _on(2027, 4, 5):
        assert _items(w["board"], words)
        from comms.models import MailHold

        MailHold.objects.update(on=False)
        assert not _items(w["board"], words)


def test_mail_is_not_held_away_from_the_live_portal(w):
    _rule("golive.first_charge_on", "2027-04-01")
    with _on(2027, 3, 25):
        assert go_live.board_items(w["board"]) == []


def test_a_date_recorded_before_the_change_asks_about_posting(w):
    _rule("golive.first_charge_on", "2027-04-01")
    GoverningRule.objects.filter(key="dues.auto_post").delete()
    words = "first monthly charge posts itself"
    with _on(2027, 3, 25):
        assert _items(w["board"], words) and not _items(w["manager"], words)
        _rule("dues.auto_post", "false")
        assert not _items(w["board"], words)


def test_nothing_is_told_by_the_day_itself_or_with_no_amount(w):
    _rule("dues.auto_post", "false")
    _rule("golive.first_charge_on", "2027-04-15")
    with _on(2027, 4, 15):
        assert autopost.missed() is None
    with _on(2027, 4, 16):
        assert autopost.missed() is not None
        _rule("dues.monthly_cents", "0")
        assert autopost.missed() is None


# --- 5. On the live portal nothing posts by itself without the date (D-FIRST-CHARGE-WAITS) ---


def _charged():
    return LedgerEntry.objects.unscoped("t").count()


def _run(year, month, day=1, hour=9):
    with _on(year, month, day, hour):
        ledger_tasks.monthly_assessments(0)
        ledger_tasks.monthly_assessments_check(0)


def test_the_live_portal_waits_for_the_first_charge_date(client, production, w):
    from comms.models import MailHold

    MailHold.get()
    _rule("dues.auto_post", "true")
    mail.outbox = []
    _run(2027, 2)
    assert _charged() == 0
    words = "Record the first portal charge date"
    with _on(2027, 2, 2):
        assert autopost.missed() is None and not mail.outbox
        assert autopost.health() == (True, "Waiting for the first portal charge date")
        (item,) = _items(w["board"], words)
        assert "golive.first_charge_on" in item.action_url
        assert not _items(w["manager"], words)
        client.force_login(w["board"])
        assert "auto-post-waiting" in client.get(reverse("ledger_home")).content.decode()
        _rule("golive.first_charge_on", "2027-04-01")
        assert not _items(w["board"], words)
    _run(2027, 3)
    assert _charged() == 0
    _run(2027, 4)
    assert _charged() == 2


def test_it_waits_for_the_date_with_mail_open_too(production, w):
    from comms.models import MailHold

    MailHold.get()
    MailHold.objects.update(on=False, changed_at=timezone.now())
    _rule("dues.auto_post", "true")
    _run(2027, 3, 30)
    _run(2027, 4)
    assert _charged() == 0
    with _on(2027, 4, 2):
        assert _items(w["board"], "Record the first portal charge date")


def test_a_month_posted_by_hand_starts_automatic_posting(client, production, w):
    _rule("dues.auto_post", "true")
    with _on(2027, 3, 20):
        client.force_login(w["board"])
        page = client.get(reverse("ledger_home")).content.decode()
        assert "auto-post-waiting" in page and "Post to every home" in page
        client.post(reverse("ledger_home"), {"period": "2027-04"})
    assert _charged() == 2
    _run(2027, 3, 21)  # April posted early: March still isn't charged by itself
    assert _charged() == 2
    _run(2027, 5)
    assert _charged() == 4


def test_a_month_posted_and_reversed_keeps_it_waiting(production, w):
    _rule("dues.auto_post", "true")
    with _on(2027, 2, 3):
        services.post_monthly_assessments(year=2027, month=2, actor=w["board"])
        for e in list(LedgerEntry.objects.unscoped("t")):
            services.reverse_entry(e, reason="Posted too early", actor=w["board"])
    before = _charged()
    _run(2027, 3)
    assert _charged() == before


def test_a_portal_that_is_not_live_posts_as_before(w):
    _rule("dues.auto_post", "true")
    _run(2027, 2)
    assert _charged() == 2


def test_an_earlier_month_posted_by_hand_starts_the_next_1st_not_this_month(client, production, w):
    _rule("dues.auto_post", "true")
    with _on(2027, 3, 20):
        client.force_login(w["board"])
        client.post(reverse("ledger_home"), {"period": "2027-02"})
        assert _charged() == 2
        assert autopost.missed() is None
        assert not _items(w["board"], "Record the first portal charge date")
        page = client.get(reverse("ledger_home")).content.decode()
        assert "auto-post-waiting" not in page and "Post to every home" in page  # March by hand
    _run(2027, 3, 21)
    assert _charged() == 2
    _run(2027, 4)
    assert _charged() == 4
    with _on(2027, 4, 2):  # March, left to the board, is named and still offered
        assert _items(w["board"], "No home was charged for March 2027")
        assert _offered(client, w["board"]) == "2027-03"
        page = client.get(reverse("ledger_home")).content.decode()
        assert "month-skipped" in page and "Post to every home" in page


def test_a_first_charge_date_in_a_past_month_names_the_month_left_out(client, production, w):
    _rule("dues.auto_post", "true")
    _run(2027, 2)
    words = "No home was charged for February 2027"
    with _on(2027, 3, 3):
        _rule("golive.first_charge_on", "2027-02-01")
    _run(2027, 3, 4)
    assert _charged() == 2  # March, by the daily check
    with _on(2027, 3, 4):
        assert _items(w["board"], words) and not _items(w["manager"], words)
        assert _offered(client, w["board"]) == "2027-02"
        assert "month-skipped" in client.get(reverse("ledger_home")).content.decode()
        client.post(reverse("ledger_home"), {"period": "2027-02"})
        assert _charged() == 4
        assert not _items(w["board"], words)
        assert "month-skipped" not in client.get(reverse("ledger_home")).content.decode()
