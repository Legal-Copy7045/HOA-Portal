"""Automations says when each one last ran, whether it did anything, and what the month's
PostGrid mail of all three came to (#702). Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from comms.models import Mailing, MailingKind, ProviderMailing, ServiceSend
from community.models import Role
from community.tests.factories import make_member
from core.failed_work import _task_names
from core.scoping import system_access
from operations import standing_runs
from operations.models import StandingAct
from operations.standing import SPECS
from operations.tests.standing_helpers import turn_on

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def w():
    return SimpleNamespace(a=make_member(board=True), b=make_member(board=True))


def ran(name, ended, *, seconds=20, status="succeeded"):
    """A background job that started ``seconds`` before it ended."""
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status) "
            "VALUES ('maintenance', %s, '{}'::jsonb, %s) RETURNING id",
            [_task_names()[name], status],
        )
        [job] = cur.fetchone()
        cur.execute("DELETE FROM procrastinate_events WHERE job_id = %s", [job])
        for kind, at in (
            ("started", ended - datetime.timedelta(seconds=seconds)),
            (status, ended),
        ):
            cur.execute(
                "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, %s, %s)",
                [job, kind, at],
            )


def said(kind, *acts):
    recent = [(at, "Did it", "") for at in acts]
    return standing_runs.words(SPECS[kind], recent, standing_runs.last_runs())


def mailed(w, kind, cents, *, letters=3, live=True, on=None, by_person=False):
    row = turn_on(kind, by=w.a, second=w.b)
    with system_access("t"):
        mailing = Mailing.objects.create(
            kind=MailingKind.LETTER,
            homes_count=1,
            letters_count=letters,
            letter_date=timezone.localdate(),
            created_by=w.a,
        )
        who = {"requested_by": w.a} if by_person else {"standing": row}
        ServiceSend.objects.create(
            mailing=mailing, provider="postgrid", token=f"t{mailing.pk}", **who
        )
        ProviderMailing.objects.create(
            mailing=mailing,
            live=live,
            estimated_cents=cents,
            pieces_count=letters,
            sent_at=on or timezone.now(),
        )


def test_every_job_named_is_a_scheduled_one():
    named = {s.job for s in SPECS.values() if s.job}
    assert named and named <= set(_task_names())


def test_a_run_that_did_something_and_one_that_did_not():
    end = timezone.now() - datetime.timedelta(hours=2)
    assert said("late_fees") == "Has not run yet."
    ran("late_fees", end)
    assert said("late_fees", end - datetime.timedelta(seconds=5)).endswith(
        "What it did is under Lately."
    )
    assert said("late_fees").endswith(": nothing to do.")
    before = said("late_fees", end - datetime.timedelta(days=9))
    assert ": nothing to do. Last did something on " in before


def test_a_run_that_failed_is_not_the_last_run():
    good = timezone.now() - datetime.timedelta(days=3)
    ran("late_fees", good)
    ran("late_fees", timezone.now(), status="failed")
    assert standing_runs.last_runs()["late_fees"][1] == good


def test_one_that_works_when_something_comes_in():
    assert said("bills_enter") == "Works when something for it comes in. Nothing yet."
    assert "Last did something on " in said("bills_enter", timezone.now())


def test_the_three_that_mail_are_added_up(w):
    month = timezone.localdate().replace(day=1)
    last_month = timezone.now() - datetime.timedelta(days=timezone.localdate().day + 1)
    mailed(w, "statements", 10_00)
    mailed(w, "collection_notices", 2_50, letters=1)
    mailed(w, "notices", 1_25, letters=1)
    mailed(w, "notices", 90_00, on=last_month)
    mailed(w, "notices", 80_00, live=False)
    mailed(w, "notices", 70_00, by_person=True)
    line = standing_runs.month_mail(set())
    assert "about $13.75 for 5 letters" in line, month


def test_no_mail_yet_and_none_of_them_on():
    assert standing_runs.month_mail(set()) == ""
    assert "nothing sent yet" in standing_runs.month_mail({"statements", "bills_enter"})


def test_the_page_shows_both_in_a_fixed_number_of_queries(w, client):
    act = turn_on("late_fees", by=w.a, second=w.b)
    client.force_login(w.a)
    url = reverse("automations")
    client.get(url)
    with CaptureQueriesContext(connection) as few:
        page = client.get(url).content.decode()
    assert 'data-testid="auto-last-late_fees"' in page and "Has not run yet." in page
    for n in range(5):
        ran("late_fees", timezone.now() - datetime.timedelta(days=n))
        ran("prepare_meetings", timezone.now() - datetime.timedelta(days=n))
        mailed(w, "statements", 1_00)
    assert act.pk and StandingAct.objects.count() == 0
    with CaptureQueriesContext(connection) as many:
        page = client.get(url).content.decode()
    assert 'data-testid="auto-month-mail"' in page and "about $5.00" in page
    asked = [q for q in many if "procrastinate" in q["sql"] or "providermailing" in q["sql"]]
    assert len(asked) == 2 and len(few)


def test_only_the_board_sees_it(w, client):
    for user in (make_member(), make_member(roles=[Role.MANAGER])):
        client.force_login(user)
        assert client.get(reverse("automations")).status_code in (403, 404)
