"""Fixes from the 0.141.0 release review of amendment voting (D-AMEND).
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from core.scoping import system_access
from governance import amendment_paper as paper
from governance import amendments, window
from governance.models_amendment_paper import AmendmentPaperCheck, AmendmentPaperScan
from governance.tests.test_amendment_paper import _marks, _png
from governance.tests.test_amendment_paper import pw as paper_world  # noqa: F401
from governance.tests.test_amendments import _after_close, _home
from governance.tests.test_amendments import w as amendment_world  # noqa: F401

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


def test_the_dashboard_never_counts_amendments_passed_before_the_teller(paper_world):  # noqa: F811
    from core.dashboard_zones import since_lines

    pw = paper_world
    owner = pw["owners"][0]
    amendments.cast(
        pw["ballot"], lot_id=_home(owner), choices=_marks(pw["ballot"], "for", "for"), actor=owner
    )
    since = timezone.now() - DAY
    with _after_close(pw):
        window.close_due()
        lines = " ".join(str(line) for line in since_lines(pw["board"], since))
    assert "passed" not in lines


def test_cast_says_nothing_about_another_homes_paper_ballot(paper_world):  # noqa: F811
    pw = paper_world
    owner = pw["owners"][0]
    paper.add_photo(pw["ref"], _png())  # the paper home's ballot waits for the teller
    with pytest.raises(amendments.AmendmentError) as refused:
        amendments.cast(
            pw["ballot"],
            lot_id=pw["paper_lot"].pk,
            choices=_marks(pw["ballot"], "for", "for"),
            actor=owner,
        )
    assert "paper ballot" not in str(refused.value)
    assert "your homes" in str(refused.value)


def test_a_mailed_ballot_that_arrived_in_time_counts_when_added_later(paper_world):  # noqa: F811
    pw = paper_world
    arrived = pw["meeting"].starts_at - DAY
    with _after_close(pw):
        scan = paper.add_mailed(
            pw["ballot"],
            reference=pw["ref"].text,
            uploaded=_png(),
            actor=pw["teller"],
            arrived=arrived,
        )
        assert scan.received_at == arrived
        row = paper.check(
            scan,
            actor=pw["teller"],
            signer_id=pw["paper_person"].pk,
            signer_name="P",
            marks=_marks(pw["ballot"], "for", "against"),
        )
    assert row.outcome == "counted"


def test_a_mailed_ballot_is_never_dated_in_the_future_or_before_opening(paper_world):  # noqa: F811
    pw = paper_world
    for arrived in (timezone.now() + DAY, pw["ballot"].opened_at - DAY):
        with pytest.raises(paper.PaperBallotError, match="after the ballot opened"):
            paper.add_mailed(
                pw["ballot"],
                reference=pw["ref"].text,
                uploaded=_png(),
                actor=pw["teller"],
                arrived=arrived,
            )
    with system_access("t"):
        assert not AmendmentPaperScan.objects.exists()


def test_the_reminder_goes_to_homes_with_an_unanswered_amendment_only(
    paper_world,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    pw = paper_world
    ballot = pw["ballot"]
    done, partly = pw["owners"][0], pw["owners"][1]
    amendments.cast(ballot, lot_id=_home(done), choices=_marks(ballot, "for", "for"), actor=done)
    amendments.cast(ballot, lot_id=_home(partly), choices=_marks(ballot, "", "for"), actor=partly)
    first = amendments.votes(ballot)[0]
    people = window._not_voted_people(first)
    from core.policy import roles_for

    assert roles_for(done).person_id not in people
    assert roles_for(partly).person_id in people
    first.refresh_from_db()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        sent = window.send_reminders(now=first.closes_at - datetime.timedelta(hours=30))
    reminders = [m for m in mail.outbox if "Vote by" in m.subject]
    assert sent >= 1 and len(reminders) == sent
    assert all("every amendment" in m.body for m in reminders)
    assert done.email not in {m.to[0] for m in reminders}


def test_a_paper_check_is_scoped_to_its_home():
    from core.scoping import ScopedQuerySet, UnscopedQueryError

    assert isinstance(AmendmentPaperCheck.objects.get_queryset(), ScopedQuerySet)
    with pytest.raises(UnscopedQueryError):
        AmendmentPaperCheck.objects.count()
