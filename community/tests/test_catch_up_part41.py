"""Catch-up part 41 for the community app. Fictional data only."""

from __future__ import annotations

import pytest
from django.utils import timezone

from audit.models import AuditEvent
from community import merges, services
from community.models import BoardSeat, OfficeHolding, SeatEndReason
from community.tests import test_person_merge as merging
from community.tests.factories import days_ago
from community.tests.test_catch_up_part20 import DAY, _merge
from community.tests.test_person_merge import _get, _twin
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult
from documents.tests.test_esign import real_pdf

pytestmark = pytest.mark.django_db

people = merging.w


# --- Seats, offices and undoing a merge (#590) --------------------------------------------------


def test_an_end_reason_changed_since_the_merge_goes_back_with_the_seat(people):
    ends = timezone.localdate() + 30 * DAY
    dup, keeper = _get(_twin().pk), people["keeper"]
    with system_access("t"):
        BoardSeat.objects.create(
            person=dup,
            seat_type="owner_elected",
            term_start=days_ago(9),
            ended_on=ends,
            end_reason=SeatEndReason.TERM_EXPIRED,
        )
    merge = _merge(dup, keeper, people)
    with system_access("t"):
        BoardSeat.objects.filter(person=keeper).update(end_reason=SeatEndReason.RESIGNED)
        merges._move_back(merge, people["board"])
        back = BoardSeat.objects.filter(person=dup).latest("pk")
    assert (back.ended_on, back.end_reason) == (ends, SeatEndReason.RESIGNED)


def test_the_reason_of_another_ending_does_not_go_back_with_the_seat(people):
    """CodeRabbit, 0.194.0: the keeper's row ended where the keeper's own seat begins."""
    today = timezone.localdate()
    dup, keeper = _get(_twin().pk), people["keeper"]
    with system_access("t"):
        BoardSeat.objects.create(
            person=dup,
            seat_type="owner_elected",
            term_start=days_ago(9),
            ended_on=today + 30 * DAY,
            end_reason=SeatEndReason.RESIGNED,
        )
        BoardSeat.objects.create(
            person=keeper, seat_type="owner_elected", term_start=today + 20 * DAY
        )
    merge = _merge(dup, keeper, people)
    with system_access("t"):
        merges._move_back(merge, people["board"])
        back = BoardSeat.objects.filter(person=dup).latest("pk")
    assert (back.ended_on, back.end_reason) == (today + 30 * DAY, SeatEndReason.RESIGNED)


def test_an_office_that_would_begin_after_the_seats_new_end_never_begins(people):
    today = timezone.localdate()
    with system_access("t"):
        seat = BoardSeat.objects.create(
            person=people["keeper"], seat_type="owner_elected", term_start=days_ago(9)
        )
        office = OfficeHolding.objects.create(
            person=people["keeper"], office="secretary", start_date=today + 20 * DAY
        )
        services.end_board_seat(
            seat, ended_on=today + 5 * DAY, reason=SeatEndReason.RESIGNED, actor=SYSTEM
        )
        office.refresh_from_db()
        assert office.end_date == office.start_date
        assert not OfficeHolding.objects.filter(pk=office.pk).active(today + 25 * DAY).exists()


def test_an_office_under_the_next_seat_stays(people):
    today = timezone.localdate()
    with system_access("t"):
        now, following = (
            BoardSeat.objects.create(
                person=people["keeper"],
                seat_type="owner_elected",
                term_start=start,
                ended_on=end,
                end_reason=SeatEndReason.TERM_EXPIRED if end else "",
            )
            for start, end in ((days_ago(9), today + 10 * DAY), (today + 10 * DAY, None))
        )
        office = OfficeHolding.objects.create(
            person=people["keeper"], office="secretary", start_date=today + 20 * DAY
        )
        services.end_board_seat(
            now, ended_on=today + 5 * DAY, reason=SeatEndReason.RESIGNED, actor=SYSTEM
        )
        office.refresh_from_db()
    assert office.end_date is None and following.pk


# --- The assistant (#615, #622) ------------------------------------------------------------------


def test_a_rating_counts_for_the_helper_that_answered(client, monkeypatch):
    from types import SimpleNamespace

    from django.contrib.sessions.backends.signed_cookies import SessionStore
    from django.test import RequestFactory

    from community import assistant, assistant_insights, assistant_views
    from community.models import AssistantQuestion

    user = merging.make_member(board=True)
    question = AssistantQuestion.objects.create(text="When is trash day?")
    now = {"helper": "acorn"}
    monkeypatch.setattr(assistant_insights, "helper_for", lambda *a, **k: now["helper"])
    counted = []
    monkeypatch.setattr(
        assistant_insights, "record_feedback", lambda q, good, *, helper: counted.append(helper)
    )
    monkeypatch.setattr(assistant.policy, "require", lambda *a, **k: None)
    request = RequestFactory().post("/", {"helpful": "yes"}, headers={"X-Assistant": "1"})
    request.user, request.session = user, SessionStore()
    answer = SimpleNamespace(question_id=question.pk, outcome="playful")
    assistant_views._remember(request, "When is trash day?", answer)
    now["helper"] = "another"
    assistant_views.assistant_feedback(request, question.pk)
    assert counted == ["acorn"]


def test_about_the_assistant_says_which_names_can_still_go():
    from pathlib import Path

    from django.conf import settings

    page = (Path(settings.BASE_DIR) / "templates/community/assistant/about.html").read_text()
    assert "a name that isn't on the register" in page and "in lower case" in page


# --- Settings import, the weather and a flagged governing document -------------------------------


def test_a_key_that_works_on_import_asks_the_tracking_again(monkeypatch):
    """#606: the "permission missing" note stayed, though the imported key had it."""
    from comms import ses
    from community import config_transfer
    from core import credential_checks

    asked = []
    monkeypatch.setattr(credential_checks, "needs_worker", lambda *a: False)
    monkeypatch.setattr(
        credential_checks, "run", lambda *a: credential_checks.TestResult(True, "ok", "Works.")
    )
    monkeypatch.setattr(ses, "ask_tracking_again", lambda: asked.append(True))
    assert config_transfer._test_key("ses", {}, actor=None, request=None).ok
    assert asked == [True]


def test_a_few_minutes_of_snow_in_a_rain_are_graded_as_their_bars_are_drawn():
    from community import weather_page as wp
    from community.tests.test_weather_page import _hour

    rows = (
        _hour((20, 0.05))
        + _hour((4, 0.11), kind="snow")  # heavy as snow, moderate as rain
        + _hour((36, 0.05))
    )
    assert wp._minutes(rows)["words"].startswith("Light to heavy rain now")


@pytest.mark.parametrize("listed", [False, True])
def test_a_flagged_governing_document_stays_in_the_audit_log(monkeypatch, listed):
    """#635: its record was undone with the upload's own transaction."""
    from community import docread
    from documents import services as documents

    board = merging.make_member(board=True)
    if listed:
        docread.upload("declaration", real_pdf(), actor=board)
    monkeypatch.setattr(documents, "scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(docread.DocReadError, match="malware"):
        docread.upload("declaration", real_pdf(), actor=board)
    assert AuditEvent.objects.filter(action="document.upload_blocked").count() == 1
