"""Catch-up part 43, unanimous written consents and the directors in office (#680)."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.utils import timezone

from community import merges
from community import services as community
from community.models import BoardSeat, Person, SeatType
from community.tests.factories import LotFactory, days_ago, make_member
from core import setup_mode
from core.policy import SYSTEM
from core.scoping import system_access
from governance import agenda, vote_record
from governance.models import BoardDecisionResult, Resolution

pytestmark = pytest.mark.django_db
SENT = datetime.datetime(2026, 12, 22, 15, 40, tzinfo=datetime.UTC)
TEXT = (
    "The Board acts by unanimous written consent.\n\n1. Self-management. The Association "
    "will manage its own affairs."
)


@pytest.fixture
def prod(settings):
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    setup_mode.start(reason="fresh install")
    assert setup_mode.on() and not setup_mode.reentry_allowed()


@pytest.fixture
def clock():
    with time_machine.travel(SENT, tick=False) as t:
        yield t


def person(u):
    with system_access("t"):
        return Person.objects.get(user=u)


@pytest.fixture
def five(clock, prod):
    # directors without homes, as on the live portal; two had no second factor yet
    return [make_member(board=True, mfa=i < 3) for i in range(5)]


def consent(five):
    item = agenda.add_item(
        title="Self-management", kind="other", needs_decision=True, motion_text=TEXT, actor=five[0]
    )
    return item, agenda.send(item, path="consent", actor=five[0])


def end_seat(u):
    with system_access("t"):
        BoardSeat.objects.filter(person=person(u), ended_on__isnull=True).update(
            ended_on=timezone.localdate(), end_reason="resigned"
        )


def outcome(d):
    r = BoardDecisionResult.objects.filter(decision=d).first()
    return r and r.outcome


def test_all_five_sign_and_it_is_recorded_once(five, clock):
    _item, d = consent(five)
    assert len(d.eligible) == 5 and d.setup_seated == 0 and d.rule == "unanimous"
    assert "5727" in d.rule_citation
    for _i, u in enumerate(five[:4]):
        clock.shift(datetime.timedelta(hours=5))
        agenda.sign(d, approve=True, actor=u)
        assert outcome(d) is None
    clock.move_to(
        datetime.datetime(2026, 12, 29, 4, 30, tzinfo=datetime.UTC)
    )  # Dec 28, 11:30 PM ET
    agenda.sign(d, approve=True, actor=five[4])
    r = Resolution.objects.get()
    assert (r.votes_for, r.votes_against, r.abstentions) == (5, 0, 0)
    assert r.adopted_on == datetime.date(2026, 12, 28) and r.number.startswith("2026-")
    assert r.text == TEXT and "setup mode" not in r.citation
    f = vote_record.facts(BoardDecisionResult.objects.get(decision=d))
    assert f.decided_on == datetime.date(2026, 12, 28) and sum(v.signed for v in f.votes) == 5
    rec = vote_record.get_or_make(BoardDecisionResult.objects.get(decision=d), actor=five[0])
    assert vote_record.by_code(rec.ref) == rec


def test_reminder_goes_once_to_those_who_have_not_signed(
    five, clock, django_capture_on_commit_callbacks
):
    _, d = consent(five)
    for u in five[:3]:
        agenda.sign(d, approve=True, actor=u)
    clock.move_to(d.closes_at - datetime.timedelta(hours=47))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert agenda.send_reminders() == 1 and agenda.send_reminders() == 0
    assert sorted(a for m in mail.outbox for a in m.to) == sorted(u.email for u in five[3:])


def test_a_signer_who_resigns_after_signing_does_not_undo_it(five):
    _, d = consent(five)
    agenda.sign(d, approve=True, actor=five[0])
    end_seat(five[0])
    for u in five[1:]:
        agenda.sign(d, approve=True, actor=u)
    assert outcome(d) == "adopted"


def test_a_director_seated_while_it_is_open_must_sign_too(five):
    _, d = consent(five)
    new = make_member(board=True)
    for u in five:
        agenda.sign(d, approve=True, actor=u)
    assert outcome(d) is None  # not without a director in office
    assert [x.pk for x in agenda.awaiting_signature(new)] == [d.pk]
    agenda.sign(d, approve=True, actor=new)
    assert outcome(d) == "adopted"
    facts = vote_record.facts(BoardDecisionResult.objects.get(decision=d))
    assert sum(v.signed for v in facts.votes) == 6


def test_the_last_missing_signer_leaving_adopts_it(five):
    _, d = consent(five)
    for u in five[:4]:
        agenda.sign(d, approve=True, actor=u)
    assert agenda.close_due() == 0
    end_seat(five[4])
    assert agenda.close_due() == 1 and outcome(d) == "adopted"
    # Nobody pressed anything: it is recorded under the last one who approved it.
    recorded = Resolution.objects.get()
    assert recorded.recorded_by == five[3] and recorded.votes_for == 4


def test_a_director_seated_while_a_consent_is_open_is_emailed(
    five, django_capture_on_commit_callbacks
):
    _, d = consent(five)
    end_seat(five[4])
    new = make_member()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        community.record_board_seat(
            person=person(new), term_start=timezone.localdate(), actor=SYSTEM
        )
    assert person(new).pk in agenda.asked(d)
    [asked] = [m for m in mail.outbox if "your answer is needed" in m.subject]
    assert asked.to == [new.email]
    mail.outbox.clear()  # someone asked when it was sent isn't told they are new
    assert agenda.ask_new_director(person(five[1])) == 0 and not mail.outbox


def test_a_consent_nobody_signed_is_not_adopted_when_everyone_leaves(five):
    _, d = consent(five)
    for u in five:
        end_seat(u)
    assert agenda.close_due() == 0 and outcome(d) is None


def test_a_director_whose_own_matter_it_is_stays_left_out(five):
    lot = LotFactory()
    community.record_ownership(
        person=person(five[4]), lot=lot, start_date=days_ago(50), actor=SYSTEM
    )
    item = agenda.add_item(
        title="Payment plan",
        kind="other",
        needs_decision=True,
        motion_text="Resolved, yes.",
        subject_lot=lot,
        actor=five[0],
    )
    d = agenda.send(item, path="consent", actor=five[0])
    assert person(five[4]).pk not in agenda.asked(d)
    with pytest.raises(agenda.AgendaError, match="own matter"):
        agenda.sign(d, approve=True, actor=five[4])


def test_all_remaining_directors_signed_after_one_resigned(five):
    _, d = consent(five)
    end_seat(five[4])
    for u in five[:4]:
        agenda.sign(d, approve=True, actor=u)
    assert outcome(d) == "adopted", "every director in office signed, yet it is not adopted"


def test_a_director_whose_record_is_merged_can_still_sign(five):
    # A director not signed up yet; the owners' import made a second record, which signs in.
    dup = community.record_person(display_name="Robin Twin", email="", actor=SYSTEM)
    community.record_board_seat(
        person=dup, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(5), actor=SYSTEM
    )
    _, d = consent(five)
    keeper = make_member()
    merges._do_merge(
        dup.pk, person(keeper).pk, actor=five[0], request=None, how=merges.MergeHow.SECOND
    )
    for u in five:
        agenda.sign(d, approve=True, actor=u)
    agenda.sign(d, approve=True, actor=keeper)
    assert outcome(d) == "adopted"


def test_a_new_director_who_approved_and_left_never_stands_in_for_one_still_missing(five):
    item, d = consent(five)
    new = make_member(board=True)
    agenda.sign(d, approve=True, actor=new)
    end_seat(new)
    for u in five[:4]:
        agenda.sign(d, approve=True, actor=u)
    assert outcome(d) is None and agenda.approvals_needed(d, agenda.tally(d)["approvals"]) == 1
    counts = agenda.open_consent_counts([item])[item.pk]
    assert (counts["approvals"], counts["eligible"]) == (5, 6)
    agenda.sign(d, approve=True, actor=five[4])
    assert outcome(d) == "adopted"


def test_two_records_merged_after_both_signed_are_one_approval(five):
    item, d = consent(five)
    for u in five[:3]:
        agenda.sign(d, approve=True, actor=u)
    one, other = person(five[0]), person(five[1])
    five[0].is_active = False  # a merge asks for a locked login
    five[0].save()
    merges._do_merge(one.pk, other.pk, actor=five[2], request=None, how=merges.MergeHow.SECOND)
    agenda.sign(d, approve=True, actor=five[3])
    assert outcome(d) is None, "one director has not signed"
    t = agenda.tally(d)
    counts = agenda.open_consent_counts([item])[item.pk]
    assert (t["approvals"], t["eligible"]) == (3, 4)
    assert (counts["approvals"], counts["eligible"]) == (3, 4)
    agenda.sign(d, approve=True, actor=five[4])
    assert outcome(d) == "adopted"
    lines = vote_record.facts(BoardDecisionResult.objects.get(decision=d)).votes
    assert len([line for line in lines if line.signed]) == 4


def test_ending_the_others_seats_never_adopts_a_consent_on_one_approval(five, client):
    _, d = consent(five)
    agenda.sign(d, approve=True, actor=five[0])
    for u in five[1:]:
        end_seat(u)
    assert agenda.close_due() == 0 and outcome(d) is None
    assert agenda.approvals_needed(d, 1) == 2  # three of the five first asked
    assert agenda.consent_unreachable(d)  # so it may go to a meeting now
    client.force_login(five[0])
    page = client.get(f"/board/agenda/{d.item_id}/").content.decode()
    assert "too few of the directors first asked are left" in page
    assert 'value="consent_to_meeting"' in page
    agenda.consent_to_meeting(d.item, actor=five[0])
    assert outcome(d) == "lapsed"
    d.item.refresh_from_db()
    assert "too few of the directors first asked are left" in d.item.outcome_note


def test_a_director_whose_seat_starts_later_is_asked_that_morning(
    five, clock, django_capture_on_commit_callbacks
):
    from governance import tasks

    consent(five)
    new = make_member()
    start = timezone.localdate() + datetime.timedelta(days=2)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        community.record_board_seat(person=person(new), term_start=start, actor=SYSTEM)
    asked = "your answer is needed"
    assert not [m for m in mail.outbox if asked in m.subject]
    clock.shift(datetime.timedelta(days=2))
    with django_capture_on_commit_callbacks(execute=True):
        tasks.prepare_meetings(timestamp=0)
    assert [m.to for m in mail.outbox if asked in m.subject] == [[new.email]]


def test_a_failed_meeting_preparation_leaves_no_director_unasked(monkeypatch):
    from governance import meeting_prep, tasks

    asked = []

    def failing():
        raise RuntimeError("made up")

    monkeypatch.setattr(meeting_prep, "run", failing)
    monkeypatch.setattr(agenda, "ask_new_directors", lambda: asked.append(1) or 1)
    with pytest.raises(RuntimeError):  # the job still shows as failed
        tasks.prepare_meetings(timestamp=0)
    assert asked == [1]
