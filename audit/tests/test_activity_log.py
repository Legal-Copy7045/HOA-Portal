"""The activity log (0.109.0, D-ACTIVITY, owner 2026-12-14: "there needs to be
a full audit log of everything the portal has done, including the background
tasks"): every audit event for the board and auditor, the portal's own work
named as such, filters, an audited CSV export, and the background jobs
copied from the worker's table before its two-week clean-up (one row per job
started from a page or failed; scheduled successes counted per day)."""

from __future__ import annotations

import datetime

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from audit import background
from audit.models import AuditEvent, Channel, WorkerDay, WorkerJob
from audit.services import record_event
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError

pytestmark = pytest.mark.django_db


def _job(task, status, finished, *, queued=None, scheduled=False):
    """A finished job in the worker's own tables (as Procrastinate leaves it);
    ``scheduled``: deferred by the scheduler (its periodic defer row)."""
    queued = queued or finished - datetime.timedelta(minutes=1)
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status, attempts) "
            "VALUES ('default', %s, '{}', 'todo', 1) RETURNING id",
            [task],
        )
        (job_id,) = cur.fetchone()
        cur.execute("UPDATE procrastinate_jobs SET status = %s WHERE id = %s", [status, job_id])
        cur.execute("DELETE FROM procrastinate_events WHERE job_id = %s", [job_id])
        for kind, at in (
            ("deferred", queued),
            ("started", finished - datetime.timedelta(seconds=5)),
            (status, finished),
        ):
            cur.execute(
                "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, %s, %s)",
                [job_id, kind, at],
            )
        if scheduled:
            cur.execute(
                "INSERT INTO procrastinate_periodic_defers (task_name, defer_timestamp, job_id, "
                "periodic_id) VALUES (%s, %s, %s, '')",
                [task, int(finished.timestamp()), job_id],
            )
    return job_id


def test_people_and_the_portals_own_work_are_listed(client):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    record_event("audit.ip_purged", metadata={"purged": 3, "retention_days": 90})
    client.force_login(board)
    page = client.get(reverse("activity_log")).content.decode()
    assert "Expired IP addresses removed from audit records" in page
    assert "The portal (background task)" in page
    page = client.get(reverse("activity_log") + "?who=portal").content.decode()
    assert 'data-testid="activity-row"' in page
    client.force_login(owner)
    assert client.get(reverse("activity_log")).status_code in (403, 404)


def test_the_auditor_reads_it_and_the_manager_does_not(client):
    client.force_login(make_member(roles=[Role.AUDITOR]))
    assert client.get(reverse("activity_log")).status_code == 200
    client.force_login(make_member(roles=[Role.MANAGER]))
    assert client.get(reverse("activity_log")).status_code in (403, 404)


def test_filter_by_area_and_the_csv_export_is_audited(client):
    board = make_member(board=True)
    record_event("audit.ip_purged", metadata={"purged": 1, "retention_days": 90})
    client.force_login(board)
    page = client.get(reverse("activity_log") + "?area=audit").content.decode()
    assert "Expired IP addresses removed" in page
    response = client.get(reverse("activity_log") + "?export=csv")
    assert response.status_code == 200 and b"audit.ip_purged" in response.content
    assert AuditEvent.objects.filter(action="list.exported", metadata__list="activity_log").exists()


def test_background_jobs_are_copied_once_and_scheduled_successes_counted(monkeypatch):
    now = timezone.now()
    sent = _job("comms.tasks.email_announcement", "succeeded", now - datetime.timedelta(hours=1))
    beat = _job(
        "core.tasks.worker_heartbeat",
        "succeeded",
        now - datetime.timedelta(hours=1),
        scheduled=True,
    )
    broke = _job(
        "core.tasks.worker_heartbeat",
        "failed",
        now - datetime.timedelta(minutes=30),
        scheduled=True,
    )
    by_hand = _job("core.tasks.worker_heartbeat", "succeeded", now - datetime.timedelta(hours=2))
    assert background.collect(now) == 3
    assert background.collect(now) == 0  # once
    runs = {r.job_id: r for r in WorkerJob.objects.all()}
    # A scheduled task started by hand is listed like any one-off job (review BUG-007).
    assert set(runs) == {sent, broke, by_hand} and beat not in runs
    assert not runs[by_hand].periodic
    assert runs[sent].task == "email_announcement" and not runs[sent].periodic
    assert runs[broke].status == "failed" and runs[broke].periodic
    with pytest.raises(AppendOnlyError):
        runs[sent].delete()


def test_a_day_of_scheduled_jobs_is_summarised_once(monkeypatch):
    day = timezone.localdate() - datetime.timedelta(days=1)
    noon = timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))
    for minutes in (0, 5, 10):
        _job(
            "core.tasks.worker_heartbeat",
            "succeeded",
            noon + datetime.timedelta(minutes=minutes),
            scheduled=True,
        )
    _job(
        "core.tasks.worker_heartbeat",
        "failed",
        noon + datetime.timedelta(minutes=15),
        scheduled=True,
    )
    _job("comms.tasks.email_announcement", "succeeded", noon)  # not scheduled: a run row
    assert background.summarise(day) == 1
    assert background.summarise(day) == 0
    row = WorkerDay.objects.get()
    assert (row.task, row.runs, row.failed) == ("worker_heartbeat", 4, 1)


def test_missed_nights_are_caught_up():
    """Review BUG-007: a night the worker was down is summarised the next night."""
    three_ago = timezone.localdate() - datetime.timedelta(days=3)
    noon = timezone.make_aware(datetime.datetime.combine(three_ago, datetime.time(12)))
    _job("core.tasks.worker_heartbeat", "succeeded", noon, scheduled=True)
    assert background.summarise() == 1
    assert WorkerDay.objects.get().day == three_ago
    assert background.summarise() == 0


def test_the_page_lists_each_days_background_jobs(client, monkeypatch):
    _job("comms.tasks.email_announcement", "failed", timezone.now())
    background.collect()
    client.force_login(make_member(board=True))
    page = client.get(reverse("activity_log")).content.decode()
    assert 'data-testid="job-row"' in page and "Announcement emails" in page
    assert "Failed" in page


def test_worker_events_name_their_channel():
    event = record_event("audit.ip_purged", metadata={"purged": 0, "retention_days": 90})
    assert event.channel == Channel.WORKER and event.actor is None


def test_a_recused_board_member_sees_only_that_something_happened(client):
    """0.109.0 review BUG-003/SEC-001/EXP-001: the applicant on the board
    sees their own ARC request's events with no voter, record or details;
    another board member sees them in full, the CSV the same."""
    from arc import services as arc
    from audit.views import RECUSED_WORDS
    from core.people import audit_name

    lot = LotFactory()
    applicant = make_member(board=True, lots=[lot])
    voter = make_member(board=True)
    req = arc.create_request(lot=lot, title="Shed", description="8x10", actor=applicant)
    record_event(
        "arc.decision_vote",
        actor=voter,
        target=req,
        metadata={"stage": "committee", "outcome": "deny", "round": 1},
    )
    url = reverse("activity_log") + "?area=arc"
    client.force_login(applicant)
    page = client.get(url).content.decode()
    rows = page.split('data-testid="activity-row"')[1:]
    assert any(RECUSED_WORDS in r for r in rows)
    assert not any(audit_name(voter) in r.split("</tr>")[0] for r in rows)
    csv = client.get(url + "&export=csv").content.decode()
    assert RECUSED_WORDS in csv and audit_name(voter) not in csv and "deny" not in csv
    client.force_login(voter)
    page = client.get(url).content.decode()
    assert RECUSED_WORDS not in page
    assert audit_name(voter) in page or "ARC decision vote recorded" in page


def test_the_auditor_sees_no_executive_session_events(client):
    """Whole-codebase review 2026-12-18 L-3: an executive session's events (the
    meeting and its records) show the auditor only that something happened; the
    board sees them in full."""
    from audit.views import RECUSED_WORDS
    from governance.models import Meeting, MeetingKind, MeetingStatus, Resolution

    board = make_member(board=True)
    auditor = make_member(roles=[Role.AUDITOR])
    exec_ = Meeting.objects.create(
        title="Executive session: fictional counsel letter", kind=MeetingKind.EXECUTIVE,
        status=MeetingStatus.SCHEDULED, starts_at=timezone.now() - datetime.timedelta(hours=2),
        created_by=board,
    )  # fmt: skip
    open_ = Meeting.objects.create(
        title="Open board meeting", kind=MeetingKind.BOARD, status=MeetingStatus.HELD,
        starts_at=timezone.now() - datetime.timedelta(hours=3), created_by=board,
    )  # fmt: skip
    res = Resolution.objects.create(
        number="X-9", kind="resolution", title="Fictional settlement", text="x",
        adopted_on=timezone.localdate(), meeting=exec_, recorded_by=board,
    )  # fmt: skip
    from governance import agenda

    agenda.add_item(
        title="Fictional counsel letter", kind="other", meeting=exec_, needs_decision=True,
        motion_text="Moved: accept the letter.", private=True, private_topic="collections",
        actor=board,
    )  # fmt: skip
    Meeting.objects.filter(pk=exec_.pk).update(status=MeetingStatus.HELD)
    record_event("meeting.status_changed", actor=board, target=exec_, metadata={"status": "held"})
    record_event(
        "resolution.recorded",
        actor=board,
        target=res,
        metadata={"number": "X-9", "kind": "resolution", "supersedes": None},
    )
    record_event("meeting.status_changed", actor=board, target=open_, metadata={"status": "held"})
    from audit.views import _meeting_field

    assert _meeting_field(Resolution) == "meeting_id"
    client.force_login(auditor)
    page = client.get(reverse("activity_log")).content.decode()
    rows = [r.split("</li>")[0] for r in page.split('data-testid="activity-row"')[1:]]
    resolution = [r for r in rows if "resolution.recorded" in r]
    meetings = [r for r in rows if "meeting.status_changed" in r]
    assert len(resolution) == 1 and RECUSED_WORDS in resolution[0]
    items = [r for r in rows if "agenda.item_added" in r]
    assert items and all(RECUSED_WORDS in r for r in items)
    # Two meetings held: only the executive session's is withheld.
    assert sorted(RECUSED_WORDS in r for r in meetings) == [False, True]
    assert "X-9" not in page
    client.force_login(board)
    page = client.get(reverse("activity_log")).content.decode()
    rows = [r.split("</li>")[0] for r in page.split('data-testid="activity-row"')[1:]]
    ours = [r for r in rows if "resolution.recorded" in r or "meeting.status_changed" in r]
    assert len(ours) == 3 and not any(RECUSED_WORDS in r for r in ours)
    assert not any(RECUSED_WORDS in r for r in rows if "agenda.item_added" in r)


def test_a_topic_request_follows_its_agenda_item():
    """0.138.0 Aikido: a topic request reaches its agenda item through a one-to-one link,
    so a private home matter's request is withheld like the item."""
    from audit.views import _parent_field
    from governance.models_agenda import AgendaItem, TopicRequest

    attr, parent = _parent_field(TopicRequest)
    assert attr == "agenda_item_id" and parent is AgendaItem


def test_live_events_of_a_private_item_on_an_open_meeting_are_withheld(client):
    """0.138.0 Aikido: live-meeting events target the meeting; one naming a private agenda
    item or an executive phase shows the auditor only that something happened, while the
    meeting's other events and the board's view stay whole."""
    from audit.views import RECUSED_WORDS
    from governance import agenda
    from governance.models import Meeting, MeetingKind, MeetingStatus

    board = make_member(board=True)
    auditor = make_member(roles=[Role.AUDITOR])
    meeting = Meeting.objects.create(
        title="Open board meeting", kind=MeetingKind.BOARD, status=MeetingStatus.SCHEDULED,
        starts_at=timezone.now() - datetime.timedelta(hours=3), created_by=board,
    )  # fmt: skip
    item = agenda.add_item(
        title="Fictional collections matter", kind="other", meeting=meeting,
        needs_decision=True, motion_text="Moved: refer it.", private=True,
        private_topic="collections", actor=board,
    )  # fmt: skip
    record_event("meeting.live_started", actor=board, target=meeting, metadata={"executive": False})
    record_event("meeting.live_item", actor=board, target=meeting, metadata={"item_id": item.pk})
    record_event("meeting.live_phase", actor=board, target=meeting, metadata={"executive": True})
    record_event("meeting.live_phase", actor=board, target=meeting, metadata={"executive": False})
    from governance.models_agenda import BoardDecision
    from governance.models_live import ActionItem

    decision = BoardDecision.objects.create(
        item=item, path="meeting", text="Moved: refer it.", rule="meeting", meeting=meeting,
        sent_by=board,
    )  # fmt: skip
    action = ActionItem.objects.create(
        meeting=meeting, item=item, text="Send the letter", assignee=board,
        due_on=timezone.localdate(), created_by=board,
    )  # fmt: skip
    from governance.models_agenda import BoardVote
    from governance.models_live import PhoneVoteAnswer

    person = board.person
    vote = BoardVote.objects.create(
        decision=decision, person=person, choice="yes", how="phone", recorded_by=board,
    )  # fmt: skip
    answer = PhoneVoteAnswer.objects.create(
        vote=vote, meeting=meeting, person=person, confirmed=False, note="Not me",
        answered_by=board,
    )  # fmt: skip
    record_event(
        "meeting.phone_vote_disputed", actor=board, target=meeting,
        metadata={"decision_id": decision.pk, "answer_id": answer.pk},
    )  # fmt: skip
    record_event(
        "meeting.phone_dispute_resolved", actor=board, target=meeting,
        metadata={"answer_id": answer.pk, "outcome": "minutes"},
    )  # fmt: skip
    record_event(
        "meeting.vote_cast", actor=board, target=meeting,
        metadata={"decision_id": decision.pk, "choice": "yes"},
    )  # fmt: skip
    record_event(
        "meeting.action_item_done", actor=board, target=meeting,
        metadata={"action_id": action.pk},
    )  # fmt: skip

    def rows(user):
        client.force_login(user)
        page = client.get(reverse("activity_log")).content.decode()
        return [r.split("</li>")[0] for r in page.split('data-testid="activity-row"')[1:]]

    seen = rows(auditor)
    started = [r for r in seen if "meeting.live_started" in r]
    assert started and not any(RECUSED_WORDS in r for r in started)
    for name in (
        "meeting.live_item",
        "meeting.live_phase",
        "meeting.vote_cast",
        "meeting.action_item_done",
        "meeting.phone_vote_disputed",
        "meeting.phone_dispute_resolved",
    ):
        mine = [r for r in seen if name in r]
        assert mine and all(RECUSED_WORDS in r for r in mine)
    live = [r for r in rows(board) if "meeting." in r]
    assert live and not any(RECUSED_WORDS in r for r in live)
    for name in ("live_started", "live_item", "live_phase", "vote_cast", "action_item_done"):
        assert any(f"meeting.{name}" in r for r in live)


def test_a_csv_export_past_the_limit_says_rows_are_missing(rf, monkeypatch):
    """CodeRabbit sweep (scoping): an export never stops silently at the
    limit; its last line says there are more, and the audit records it."""
    from audit.models import AuditEvent as Event
    from community.tests.factories import make_member
    from core import lists

    monkeypatch.setattr(lists, "EXPORT_MAX_ROWS", 3)
    request = rf.get("/x")
    request.user = make_member(board=True)
    body = lists.csv_response(
        request, "t", ["n"], ([i] for i in range(5)), audit_kind="test_list"
    ).content.decode()
    lines = body.strip().splitlines()
    assert lines[1:4] == ["0", "1", "2"] and "there are more" in lines[-1]
    event = Event.objects.get(action="list.exported", metadata__list="test_list")
    assert event.metadata == {"list": "test_list", "rows": 3, "cut": True}
    body = lists.csv_response(
        request, "t", ["n"], ([i] for i in range(3)), audit_kind="test_list2"
    ).content.decode()
    assert "there are more" not in body


def test_the_sysadmin_log_withholds_a_private_item_from_the_auditor(client):
    """CodeRabbit sweep (templates-2): a board member who is also a sysadmin
    adds a private agenda item; the auditor's sysadmin log and its CSV keep
    the time and action only."""
    from audit.views import RECUSED_WORDS
    from governance import agenda
    from governance.models import Meeting, MeetingKind, MeetingStatus

    admin = make_member(board=True, roles=[Role.SYSADMIN])
    auditor = make_member(roles=[Role.AUDITOR])
    meeting = Meeting.objects.create(
        title="Open board meeting", kind=MeetingKind.BOARD, status=MeetingStatus.SCHEDULED,
        starts_at=timezone.now() + datetime.timedelta(days=3), created_by=admin,
    )  # fmt: skip
    item = agenda.add_item(
        title="Fictional collections matter", kind="other", meeting=meeting,
        needs_decision=True, motion_text="Moved: refer it.", private=True,
        private_topic="collections", actor=admin,
    )  # fmt: skip
    assert AuditEvent.objects.filter(
        action="agenda.item_added", target_id=str(item.pk), actor_is_sysadmin=True
    ).exists()
    client.force_login(auditor)
    page = client.get(reverse("sysadmin_activity")).content.decode()
    assert RECUSED_WORDS in page and f"item_id={item.pk}" not in page
    csv = client.get(reverse("sysadmin_activity"), {"export": "csv"}).content.decode()
    assert RECUSED_WORDS in csv and f"item_id={item.pk}" not in csv


def test_the_who_list_names_nobody_behind_a_withheld_event(client):
    """CodeRabbit ledger-money-1 F006: the row hid the person, the Who list named them."""
    from community.models import Person
    from core.people import audit_name
    from governance.models import Meeting, MeetingKind, MeetingStatus

    writer = make_member(board=True, email="wren@example.test")
    Person.objects.unscoped("t").filter(user=writer).update(display_name="Wren Withheld (demo)")
    auditor = make_member(roles=[Role.AUDITOR])
    meeting = Meeting.objects.create(
        title="Executive session", kind=MeetingKind.EXECUTIVE, status=MeetingStatus.SCHEDULED,
        starts_at=timezone.now() + datetime.timedelta(days=3), created_by=writer,
    )  # fmt: skip
    record_event("meeting.created", actor=writer, target=meeting, metadata={"kind": "executive"})
    client.force_login(auditor)
    page = client.get(reverse("activity_log")).content.decode()
    assert audit_name(writer) not in page and f'value="{writer.pk}"' not in page
    # Nor by asking for them.
    asked = client.get(reverse("activity_log"), {"who": writer.pk})
    assert asked.context["who"] == ""
    client.force_login(writer)
    assert audit_name(writer) in client.get(reverse("activity_log")).content.decode()
