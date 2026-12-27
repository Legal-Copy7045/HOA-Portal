"""The scheduled jobs as a timeline, what a new time meets, and Autoschedule (D-JOB-PLAN,
owner 2026-12-26: "show a timeline, daily and weekly/monthly ... what it conflicts with ... an
"autoschedule" feature that would adjust the schedule to be operable with spacing")."""

from __future__ import annotations

import datetime
import html
import itertools
import re

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import job_plan, job_times, restart_window
from core.models import BackupSchedule, HostTask, JobTime
from core.policy import PermissionDenied
from core.tests.test_scheduled_jobs import _at, _window

pytestmark = pytest.mark.django_db
T = datetime.time


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def _ran(task: str, *seconds: float, status="succeeded", days_ago=0) -> None:
    """Runs of ``task`` that took this long, in the worker's own tables."""
    end = timezone.now() - datetime.timedelta(days=days_ago, hours=1)
    with connection.cursor() as cur:
        for took in seconds:
            cur.execute(
                "INSERT INTO procrastinate_jobs (queue_name, task_name, status) "
                "VALUES ('default', %s, %s) RETURNING id",
                [task, status],
            )
            [job] = cur.fetchone()
            cur.execute("DELETE FROM procrastinate_events WHERE job_id = %s", [job])
            for kind, at in (("started", end - datetime.timedelta(seconds=took)), (status, end)):
                cur.execute(
                    "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, %s, %s)",
                    [job, kind, at],
                )


def _text(response) -> str:
    return re.sub(r"\s+", " ", html.unescape(response.content.decode()))


def _set(name: str, at: datetime.time) -> None:
    JobTime.objects.create(name=name, run_at=at, before_at=at, starts_on=datetime.date(2026, 1, 1))


# --- How long a job takes ----------


def test_a_length_is_the_longest_run_without_the_one_odd_one():
    _ran("ledger.tasks.late_fees", 61, 20)
    _ran("ledger.tasks.overdue_interest", 10, 10, 130, 10, 4000)
    _ran("ledger.tasks.monthly_assessments", 900, status="failed")
    _ran(job_times._usual()["reserve_year_end"][0], 500, days_ago=15)
    now = job_plan.slots()
    assert now["reserve_year_end"].estimate  # too long ago
    assert (now["late_fees"].length, now["late_fees"].estimate) == (2, False)
    assert now["overdue_interest"].length == 3
    assert (now["monthly_assessments"].length, now["monthly_assessments"].estimate) == (1, True)


def test_the_backup_takes_as_long_as_its_last_ones_and_is_left_out_when_off():
    assert (job_plan.backup().length, job_plan.backup().estimate) == (15, True)
    end = timezone.now()
    HostTask.objects.create(
        kind=HostTask.Kind.BACKUP,
        state=HostTask.State.SUCCEEDED,
        started_at=end - datetime.timedelta(minutes=7),
        finished_at=end,
    )
    assert (job_plan.backup().length, job_plan.backup().estimate) == (7, False)
    BackupSchedule.objects.update_or_create(pk=1, defaults={"mode": BackupSchedule.Mode.OFF})
    assert job_plan.backup() is None


# --- The timeline ----------


def test_the_day_lists_every_job_with_its_length_and_what_it_overlaps(client, admin):
    _ran("ledger.tasks.late_fees", 170)
    _set("reserve_year_end", T(11, 32))
    client.force_login(admin)
    page = _text(client.get(reverse("scheduled_jobs")))
    for name in job_times.JOBS:
        assert f'data-testid="job-{name}"' in page, name
    row = page.split('data-testid="job-late_fees"')[1].split("</tr>")[0]
    assert "11:31 AM" in row and "about 3 min" in row and "estimate" not in row
    assert "Overlaps The reserve's year-end figures (11:32 AM)" in row
    assert 'x="31" width="3"' in row
    assert 'data-testid="job-backup"' in page and 'data-testid="window-row"' in page
    assert 'data-testid="overlap-count"' in page


def test_jobs_on_different_days_do_not_overlap():
    _set("weekly_digest", T(9, 0))  # Mondays
    _set("vendor_reminders", T(9, 0))  # Monday to Friday
    _set("monthly_assessments", T(5, 11))  # the 1st, which can be a Monday
    now = job_plan.slots()
    names = {n: {o.name for o in job_plan.overlaps(now[n], now.values())} for n in now}
    assert "vendor_reminders" in names["weekly_digest"]
    assert "read_service_bills" in names["monthly_assessments"]
    assert now["vendor_reminders"].days == frozenset(range(5))
    sunday = job_plan.Slot(**{**now["weekly_digest"].__dict__, "days": frozenset({6})})
    assert not job_plan._meet(sunday, now["vendor_reminders"])


def test_an_overlap_over_midnight_is_seen():
    now = job_plan.slots()
    late = job_plan.Slot(**{**now["growth_snapshot"].__dict__, "start": 1430, "length": 40})
    early = job_plan.Slot(**{**now["weekly_digest"].__dict__, "start": 15, "days": frozenset({0})})
    assert job_plan._meet(late, early) and job_plan._meet(early, late)
    friday = job_plan.Slot(**{**late.__dict__, "days": frozenset({4})})
    assert not job_plan._meet(friday, early) and not job_plan._meet(early, friday)
    sunday = job_plan.Slot(**{**late.__dict__, "days": frozenset({6})})
    assert job_plan._meet(sunday, early)


def test_the_week_and_the_month_show_what_does_not_run_every_day(client, admin, monkeypatch):
    _at(monkeypatch, 2027, 1, 28)  # a Thursday
    JobTime.objects.create(
        name="monthly_assessments",
        run_at=T(6, 30),
        before_at=T(5, 23),
        starts_on=datetime.date(2027, 1, 29),
    )
    client.force_login(admin)
    page = _text(client.get(reverse("scheduled_jobs"), {"view": "week"}))
    days = page.split('<ol class="day-grid">')[1].split("</ol>")[0].split("<li")[1:]
    assert len(days) == 7 and "Thu, Jan 28" in days[0] and "today" in days[0]
    first = next(d for d in days if "Mon, Feb 1" in d)
    assert "6:30 AM</strong> Posting the monthly assessment" in first
    assert "Weekly summary emails" in first
    sunday = next(d for d in days if "Sun, Jan 31" in d)
    assert "1:30 AM</strong> Updates of the server's own software" in sunday
    assert "Late fees" not in "".join(days)
    page = _text(client.get(reverse("scheduled_jobs"), {"view": "month", "month": "2027-01"}))
    assert "<h2>January 2027</h2>" in page and page.count('class="blank"') == 5
    first = page.split(">Fri 1<")[1].split("</li>")[0]
    assert "5:23 AM</strong> Posting the monthly assessment" in first  # its time that day
    assert "3 Monday to Friday jobs" in first and "weekly" not in first
    assert "4 weekly jobs" in page.split(">Mon 4<")[1].split("</li>")[0]
    assert (
        "?view=month&amp;month=2027-02"
        in client.get(
            reverse("scheduled_jobs"), {"view": "month", "month": "2027-01"}
        ).content.decode()
    )


@pytest.mark.parametrize("month", ["", "2027-13", "nonsense", "0001-01", "9999-12"])
def test_a_month_that_makes_no_sense_shows_this_one(client, admin, monkeypatch, month):
    _at(monkeypatch, 2027, 3, 10)
    client.force_login(admin)
    page = client.get(reverse("scheduled_jobs"), {"view": "month", "month": month})
    assert page.status_code == 200 and "<h2>March 2027</h2>" in page.content.decode()


def test_a_window_over_midnight_puts_the_servers_update_on_its_day(admin, monkeypatch):
    _at(monkeypatch, 2027, 1, 28)
    restart_window.save(admin, **_window(start=T(23, 50), end=T(0, 20), software_day=6))
    dates = job_plan.week()
    [day] = [d["date"] for d in dates if any("server's own" in i[1] for i in d["items"])]
    assert day == datetime.date(2027, 2, 1)  # Sunday night, five past midnight
    assert job_plan._window_bars() == [(0, 20), (1430, 10)]


# --- What a new time would meet ----------


def _check(client, name, at):
    return client.get(
        reverse("job_time", args=[name]), {"run_at": at}, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
    )


def test_a_time_shows_its_overlaps_and_the_nearest_free_time_before_it_is_saved(client, admin):
    _ran(job_times._usual()["bank_feed_sync"][0], 200)
    client.force_login(admin)
    page = _text(_check(client, "late_fees", "10:55"))
    assert "<html" not in page and 'data-testid="check-overlaps"' in page
    assert "10:53 AM to 10:57 AM" in page
    assert 'data-set-time="11:02"' in page  # ends 10:57, five minutes of room
    assert 'data-testid="check-free"' in _text(_check(client, "late_fees", "11:02"))
    refused = _text(_check(client, "late_fees", "09:00"))
    assert "This time can't be used." in refused and "has to run first" in refused
    assert not JobTime.objects.exists()
    # An overlap is advice: it can be saved.
    url = reverse("job_time", args=["late_fees"])
    assert client.post(url, {"run_at": "10:55"}).status_code == 302
    # The whole page too, for a browser without the script.
    page = _text(client.get(url, {"run_at": "11:02"}))
    assert 'value="11:02"' in page and 'data-testid="check-free"' in page


def test_a_backup_over_midnight_is_drawn_where_it_overlaps(admin):
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": T(23, 50)})
    around = job_plan.check("growth_snapshot", T(0, 15))["around"]
    row = next(line for line in around if line["slot"].name == "backup")
    assert row["x"] == 35  # 25 minutes before, in a view that starts an hour before
    assert around.index(row) < next(i for i, line in enumerate(around) if line["own"])


def test_a_moved_job_names_the_time_that_counts_until_then(client, admin):
    job_times.save(admin, "late_fees", T(11, 2))  # earlier on the clock than its 11:31
    client.force_login(admin)
    page = _text(client.get(reverse("scheduled_jobs")))
    assert "11:02 AM from tomorrow</strong>, until then 11:31 AM." in page


@pytest.mark.parametrize("at", ["25:00", "noon", ""])
def test_a_time_that_is_none_shows_the_page_as_it_was(client, admin, at):
    client.force_login(admin)
    page = _check(client, "late_fees", at)
    assert page.status_code == 200 and 'value="11:31"' in page.content.decode()


def test_a_long_job_before_the_window_is_pointed_out(client, admin):
    _ran(job_times._usual()["growth_snapshot"][0], 600)
    client.force_login(admin)
    assert "when the restart window begins" in _text(_check(client, "growth_snapshot", "00:55"))


# --- Autoschedule ----------


def _sound(times: dict[str, datetime.time], space: int) -> None:
    """Every rule kept, and room between any two jobs that share a day."""
    window, fixed = restart_window.current(), job_plan.backup()
    for name, at in times.items():
        assert not job_times.problem(name, at, times, window), name
    slots = [*job_plan.slots(times).values(), fixed]
    for a, b in itertools.combinations(slots, 2):
        assert not job_plan._meet(a, b, space), (a.name, b.name)


@pytest.mark.parametrize("space", job_plan.SPACES)
def test_autoschedule_gives_every_job_room_and_keeps_every_rule(client, admin, space):
    _ran(job_times._usual()["record_chain_nightly"][0], 700)
    _ran(job_times._usual()["bank_feed_sync"][0], 260)
    client.force_login(admin)
    before = job_times.coming()
    page = _text(client.get(reverse("autoschedule"), {"space": space}))
    plan = job_plan.propose(space)
    assert plan.moves and not plan.stuck and not JobTime.objects.exists()
    for move in plan.moves:
        row = page.split(f'data-testid="move-{move.slot.name}"')[1].split("</tr>")[0]
        assert move.slot.at in row and move.new in row
    token = re.search(r'name="plan" value="([^"]+)"', page)[1]
    assert client.post(reverse("autoschedule"), {"plan": token}).status_code == 302
    after = job_times.coming()
    _sound(after, space)
    moved = {name for name in after if after[name] != before[name]}
    # That morning's requests are in the agenda, plans before fees, records checked at night.
    assert after["arc_deemed_approvals"] < after["prepare_meetings"]
    assert after["payment_plans"] < after["late_fees"] < after["collection_notices"]
    assert after["record_chain_nightly"] <= T(8, 0)
    assert (
        moved
        == {m.slot.name for m in plan.moves}
        == set(JobTime.objects.values_list("name", flat=True))
    )
    assert job_times.in_force() == before  # from tomorrow
    events = AuditEvent.objects.filter(action="system.job_time_saved")
    assert {e.metadata["job"] for e in events} == moved
    assert all(e.metadata["auto"] and e.actor == admin for e in events)
    # Pressed again, there is nothing left to do.
    assert not job_plan.propose(space).moves
    assert "Nothing to move." in _text(client.get(reverse("autoschedule"), {"space": space}))


def test_autoschedule_never_moves_a_job_that_runs_every_few_minutes_or_hours(client, admin):
    """Owner 2026-12-27: "make sure it doesn't move anything that is designed to operate every X
    minutes, to make it not follow the pattern"."""
    from procrastinate.contrib.django import app

    from core import job_health, schedule

    before = {key: pt.cron for key, pt in app.periodic_registry.periodic_tasks.items()}
    many = {
        key
        for key, cron in before.items()
        if len(job_times._fires(schedule.LOCAL.get(key, cron))) > 1
    }
    names = {job_health.short_name(task) for task, _pid in many}
    assert len(names) > 5
    assert not names & set(job_plan.slots())  # so it is in no proposal, whatever the space
    for space in job_plan.SPACES:
        assert not names & {m.slot.name for m in job_plan.propose(space).moves}
    client.force_login(admin)
    page = client.get(reverse("autoschedule"))
    assert f"The {len(job_times.fixed())} jobs that run every few minutes or hours" in _text(page)
    # A proposal that names one anyway saves nothing, and an applied one leaves them as they are.
    now = job_times.coming()
    name = sorted(names)[0]
    with pytest.raises(job_times.TimeRefused):
        job_times.save_all(admin, {name: T(3, 0)}, now)
    assert not JobTime.objects.exists()
    assert job_plan.apply(admin, job_plan.propose().token) > 0
    assert not names & set(JobTime.objects.values_list("name", flat=True))
    assert not many & set(job_times.crons())


def test_a_job_waiting_for_one_that_moves_is_not_named_as_stuck(admin):
    _set("payment_plans", T(14, 0))  # after the fees that count on it, as 0.205.0 allowed
    plan = job_plan.propose()
    assert not plan.stuck
    job_plan.apply(admin, plan.token)
    times = job_times.coming()
    assert times["payment_plans"] < times["late_fees"] < times["collection_notices"]


def test_autoschedule_leaves_money_jobs_alone_when_another_can_move():
    _set("growth_snapshot", T(11, 31))
    plan = job_plan.propose()
    assert "late_fees" not in {m.slot.name for m in plan.moves}
    assert "growth_snapshot" in {m.slot.name for m in plan.moves}


def test_a_job_without_free_time_stays_and_is_named(client, admin):
    """The check of the assessment runs between 6:00 AM and noon; here a job fills it all."""
    _ran(job_times._usual()["own_era_check"][0], 6 * 3600 + 60)
    _set("own_era_check", T(6, 0))
    plan = job_plan.propose()
    assert "monthly_assessments_check" in {s.name for s in plan.stuck}
    client.force_login(admin)
    page = _text(client.get(reverse("autoschedule")))
    assert "No free time was found for:" in page
    job_plan.apply(admin, plan.token)
    page = _text(client.get(reverse("autoschedule")))
    assert "No free time was found for:" in page and "Nothing to move." not in page
    times, window = job_times.coming(), restart_window.current()
    assert not [n for n, at in times.items() if job_times.problem(n, at, times, window)]


def test_every_job_goes_back_to_its_usual_time_in_one_press(client, admin):
    job_plan.apply(admin, job_plan.propose().token)
    assert job_times.changed()
    client.force_login(admin)
    page = client.get(reverse("autoschedule"), {"to": "usual"})
    assert "Back to the usual times" in page.content.decode()
    token = page.context["plan"].token
    assert client.post(reverse("autoschedule"), {"plan": token}).status_code == 302
    assert not job_times.changed()


def test_a_proposal_from_before_another_change_saves_nothing(client, admin):
    token = job_plan.propose().token
    job_times.save(admin, "late_fees", T(11, 40))
    client.force_login(admin)
    page = client.post(reverse("autoschedule"), {"plan": token})
    assert page.status_code == 400 and "nothing was saved" in _text(page)
    assert JobTime.objects.count() == 1


@pytest.mark.parametrize("what", ["backup", "window", "there and back"])
def test_a_proposal_from_before_anything_around_it_changed_saves_nothing(admin, what):
    token = job_plan.propose().token
    if what == "backup":
        BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": T(4, 0)})
    elif what == "window":
        restart_window.save(admin, **_window(start=T(1, 0), end=T(2, 10)))
    else:
        job_times.save(admin, "late_fees", T(11, 40))
        job_times.save(admin, "late_fees", T(11, 31))
    before = job_times.coming()
    with pytest.raises(job_times.TimeRefused, match="nothing was saved"):
        job_plan.apply(admin, token)
    assert job_times.coming() == before


def test_the_usual_times_are_refused_when_the_window_is_over_one(admin):
    _set("summarise_background_day", T(3, 0))
    restart_window.save(admin, **_window(start=T(0, 10), end=T(1, 0)))
    with pytest.raises(job_times.TimeRefused, match="The restart window is 12:10 AM"):
        job_plan.apply(admin, job_plan.propose_usual().token)
    assert job_times.coming()["summarise_background_day"] == T(3, 0)


@pytest.mark.parametrize("token", ["", "made-up", "e30:1abc:def"])
def test_a_made_up_or_old_proposal_saves_nothing(client, admin, monkeypatch, token):
    client.force_login(admin)
    assert client.post(reverse("autoschedule"), {"plan": token}).status_code == 400
    good = job_plan.propose().token
    monkeypatch.setattr(job_plan, "SHOWN_FOR", -1)
    assert client.post(reverse("autoschedule"), {"plan": good}).status_code == 400
    assert not JobTime.objects.exists()


@pytest.mark.parametrize("who", ["board", "manager", "auditor", "owner"])
def test_only_a_sysadmin_uses_autoschedule(client, who):
    user = {
        "board": lambda: make_member(board=True, lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "owner": lambda: make_member(lots=[LotFactory()]),
    }[who]()
    token = job_plan.propose().token
    client.force_login(user)
    assert client.get(reverse("autoschedule")).status_code == 403
    assert client.post(reverse("autoschedule"), {"plan": token}).status_code == 403
    assert _check(client, "late_fees", "11:40").status_code == 403
    with pytest.raises(PermissionDenied):
        job_plan.apply(user, token)
    if who == "board":
        page = client.get(reverse("scheduled_jobs")).content.decode()
        assert reverse("autoschedule") not in page
    assert not JobTime.objects.exists()
