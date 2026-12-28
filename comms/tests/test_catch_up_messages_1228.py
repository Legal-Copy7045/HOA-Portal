"""Small points left on messages, announcements, reminders and drafts (issues 810, 818, 785,
789, 822 and others; D-SWEEP-MESSAGES-1228). Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import background_kinds, board_notice, drafts, owner_comms, push, rsvp, services, tasks
from comms.models import (
    Announcement,
    BoardNotice,
    CommunicationKind,
    Event,
    OwnerCommunication,
    SavedDraft,
    ThreadMessage,
)
from comms.tests.test_catch_up_part44_texts import _going, _move, _waits
from comms.tests.test_events_077 import h  # noqa: F401
from comms.tests.test_owner_comms_083 import _ask_for, _drafted, w  # noqa: F401
from comms.tests.test_sms import fake  # noqa: F401
from community import howtos
from community.tests.factories import LotFactory, make_member
from core import approval_rules, setup_mode
from core.models import BackgroundRun, FeatureSetting
from core.scoping import system_access
from operations import services as operations
from operations import volunteering
from operations.models import Vendor

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


# --- Announcements -----------------------------------------------------------------------------


def _mailed(board):
    with system_access("t"):
        comm = OwnerCommunication.objects.create(
            kind=CommunicationKind.ANNOUNCEMENT,
            subject="Pool",
            body="x",
            notice_date=timezone.localdate(),
        )
    services.publish_announcement(title="Pool", body="x", actor=board, communication=comm)
    return comm


def _run(comm, **params):
    return BackgroundRun.objects.create(
        kind=owner_comms.RUN,
        key=f"{owner_comms.RUN}:{comm.pk}",
        params={"communication_id": comm.pk, **params},
        state=BackgroundRun.State.RUNNING,
        done=1,
        total=3,
    )


def test_people_recorded_as_not_emailed_are_not_emailed_by_a_resumed_run(board, monkeypatch):
    comm = _mailed(board)
    run = _run(comm, stopped=[2, 3])  # recorded, then the server stopped; it is put back since
    monkeypatch.setattr(owner_comms, "release_of", lambda c: object())
    monkeypatch.setattr(owner_comms, "email_people", lambda c: [1, 2, 3])
    monkeypatch.setattr(owner_comms, "email_text", lambda c: ("Pool", "x"))
    monkeypatch.setattr(owner_comms, "deliver_emails", lambda *a, **k: pytest.fail("emailed"))
    words, _url = background_kinds.owner_communication(run, None)
    assert "1 owner(s) had been emailed, 2 were not" in words


def test_stopped_emails_are_said_before_the_run_has_ended(board):
    comm = _mailed(board)
    _run(comm)
    assert owner_comms.emails_left(comm) == "waiting"
    BackgroundRun.objects.update(params={"communication_id": comm.pk, "stopped": [2]})
    assert owner_comms.emails_left(comm) == "stopped"


def test_a_correction_is_not_put_back_beside_the_one_posted_in_its_place(client, board):
    first = services.publish_announcement(title="May 1", body="x", actor=board)
    wrong = services.correct_announcement(first, title="May 8", body="x", actor=board)
    services.set_taken_down(wrong, down=True, actor=board)
    right = services.correct_announcement(first, title="May 9", body="x", actor=board)
    client.force_login(board)
    url = reverse("announcement_take_down", args=[wrong.pk])
    page = client.post(url, {"action": "put_back"}, follow=True).content.decode()
    assert "Not put back" in page and "May 9" in page
    assert [a.pk for a in Announcement.objects.all().current()] == [right.pk]
    services.set_taken_down(right, down=True, actor=board)
    client.post(url, {"action": "put_back"})
    assert [a.pk for a in Announcement.objects.all().current()] == [wrong.pk]


def test_a_correction_of_a_correction_is_not_put_back_beside_a_newer_one(board):
    first = services.publish_announcement(title="May 1", body="x", actor=board)
    second = services.correct_announcement(first, title="May 8", body="x", actor=board)
    third = services.correct_announcement(second, title="May 9", body="x", actor=board)
    for row in (third, second):
        services.set_taken_down(row, down=True, actor=board)
    now = services.correct_announcement(first, title="May 10", body="x", actor=board)
    with pytest.raises(services.CommsError, match="May 10"):
        services.set_taken_down(third, down=False, actor=board)
    assert [a.pk for a in Announcement.objects.all().current()] == [now.pk]


# --- Reminders ---------------------------------------------------------------------------------


def test_a_phone_alert_already_queued_is_not_sent_for_a_canceled_event(monkeypatch):
    monkeypatch.setattr(push, "available", lambda request=None: True)
    monkeypatch.setattr("core.reminders.still", lambda reference, user=None: reference == "")
    monkeypatch.setattr(push, "_key", lambda name: pytest.fail("went on to send"))
    counts = tasks.send_push(user_ids=[1], title="Reminder", path="/calendar/", reminder="event:1")
    assert counts == {"sent": 0, "failed": 0, "removed": 0}


def test_a_board_notice_nobody_needs_any_more_is_not_counted_as_sent(board, monkeypatch):
    BoardNotice.objects.create(
        subject="Renewals",
        body="x",
        reminder="renewals:x",
        next_try_at=timezone.now() - datetime.timedelta(minutes=1),
    )
    monkeypatch.setattr("core.reminders.still", lambda reference, user=None: False)
    assert board_notice.sweep() == 0
    assert BoardNotice.objects.get().sent_at is not None and mail.outbox == []


@pytest.mark.parametrize(("needed", "recorded"), [(False, 0), (True, 1)])
def test_a_volunteer_notice_dropped_just_before_it_went_can_go_later(monkeypatch, needed, recorded):
    kept = []
    monkeypatch.setattr(volunteering, "_record_notice", lambda *notice: kept.append(notice))
    monkeypatch.setattr("core.reminders.still", lambda reference, user=None: needed)
    counts, run = mock.Mock(sent=0, failed=0), volunteering._Run()
    run.start(("activity", "turn", "open"), counts, "volunteer_gap:open/1")
    run.settle(counts)  # nothing went and nothing failed
    assert len(kept) == recorded


def test_an_event_changed_and_changed_back_on_its_last_day_tells_nobody(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, datetime.timedelta(hours=25))
    start = e.starts_at
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], starts_at=start + datetime.timedelta(hours=1))
        assert _waits(e)  # nobody was told yet
        soon = timezone.now() + datetime.timedelta(hours=2)
        with mock.patch.object(timezone, "now", return_value=soon):
            _move(e, h["board"], starts_at=start)
    assert mail.outbox == [] and not _waits(e)
    assert Event.objects.get(pk=e.pk).rsvp_reminded_at is None  # its reminder still goes


def test_a_second_change_on_the_last_day_names_all_that_changed(
    h,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    e = _going(h, datetime.timedelta(hours=25))
    with django_capture_on_commit_callbacks(execute=True):
        _move(e, h["board"], location="The pond")
        _move(e, h["board"], starts_at=timezone.now() + datetime.timedelta(hours=20))
    (told,) = mail.outbox
    assert "New time and place" in told.subject and rsvp.when_words(e) in told.body


@pytest.mark.parametrize(("moved", "emailed"), [(True, 0), (False, 1)])
def test_a_hearing_email_tried_again_is_dropped_once_the_hearing_moved(monkeypatch, moved, emailed):
    from compliance import services as compliance

    first = datetime.datetime(2027, 3, 9, 19, tzinfo=datetime.UTC)
    now = first + datetime.timedelta(days=7) if moved else first
    model = mock.MagicMock()
    model.objects.select_related.return_value.filter.return_value.first.return_value = mock.Mock(
        state="hearing", hearing_at=now
    )
    monkeypatch.setattr(compliance, "Violation", model)
    sent = mock.Mock(return_value=True)
    monkeypatch.setattr(compliance, "email_owner", sent)
    assert compliance.email_owner_again(1, "hearing", "hash", hearing=first.isoformat())
    assert sent.call_count == emailed


# --- Drafts ------------------------------------------------------------------------------------


def test_a_draft_saved_again_since_is_not_deleted_unseen(client, board):
    draft = drafts.save(board, drafts.ANNOUNCEMENT, {"title": "Pool"})
    client.force_login(board)
    shown = client.get(reverse("announcements")).content.decode()
    old = drafts.ref(draft)
    assert f'name="draft" value="{old}"' in shown
    drafts.save(board, drafts.ANNOUNCEMENT, {"title": "Pool", "body": "More", "draft": old})
    url = reverse("draft_delete", args=[drafts.ANNOUNCEMENT, draft.pk])
    assert "Not deleted" in client.post(url, {"draft": old}, follow=True).content.decode()
    now = SavedDraft.objects.get()
    client.post(url, {"draft": drafts.ref(now)})
    assert not SavedDraft.objects.exists()


def test_a_reply_too_long_to_keep_is_given_back(client):
    owner = make_member(lots=[lot := LotFactory()])
    req = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Gate", description="Stuck",
        share_with_household=False, actor=owner,
    )  # fmt: skip
    words = "It sticks. " * (drafts.MAX_CHARS // 10)
    client.force_login(owner)
    page = client.post(
        reverse("thread_post", args=["request", req.pk]),
        {"body": words, "step": drafts.STEP},
        follow=True,
    ).content.decode()
    assert "too long to keep" in page and words.strip() in page
    assert not SavedDraft.objects.exists() and not ThreadMessage.objects.exists()


def test_a_correction_that_differs_only_in_its_title_keeps_both_titles(board):
    drafts.save(board, drafts.CORRECTION, {"title": "May 8", "body": "Come along."}, key="7")
    for _ in range(2):  # pressed twice: once
        drafts.save(board, drafts.CORRECTION, {"title": "May 9", "body": "Come along."}, key="7")
    kept = SavedDraft.objects.get().data
    assert kept["title"] == "May 8" and kept["body"] == "Come along.\n\nMay 9"
    for _ in range(2):  # both differ
        drafts.save(board, drafts.CORRECTION, {"title": "May 10", "body": "Stay."}, key="7")
    assert SavedDraft.objects.get().data["body"] == "Come along.\n\nMay 9\n\nMay 10\nStay."


def test_a_refused_urgent_text_is_given_back_when_no_draft_can_be_kept(
    client,
    board,
    fake,  # noqa: F811
    monkeypatch,
):
    from comms import sms
    from comms.tests.test_announcement_preview import FORM

    def refuse(**kwargs):
        raise sms.SmsError("Nobody has opted in.")

    monkeypatch.setattr(sms, "send_urgent_notice", refuse)
    monkeypatch.setattr("community.services.sms_recipients", lambda: ["+12155550123"])
    FeatureSetting.objects.create(key="sms", enabled=True)
    for n in range(drafts.MOST):
        drafts.save(board, drafts.URGENT_TEXT, {"message": str(n)})
    client.force_login(board)
    data = {k: v for k, v in FORM.items() if k != "also_mail"}
    data |= {"urgent": "on", "send_text": "on", "text_message": "Water off tonight"}
    page = client.post(reverse("announcements"), data, follow=True).content.decode()
    assert "You wrote: Water off tonight" in page and "kept as a draft" not in page


# --- Approving ---------------------------------------------------------------------------------


def test_setup_mode_asks_for_the_check_before_it_records_an_approval(client, w):  # noqa: F811
    _ask_for(approval_rules.TWO)
    setup_mode.start()
    _sa, comm = _drafted(w)
    client.force_login(w["board2"])
    response = client.post(reverse("owner_communication_approve", args=[comm.pk]))
    assert response.status_code == 302 and str(comm.pk) not in response["Location"].split("?")[0]
    assert not owner_comms.status(comm).approvers
    # Said to wait for another board member: that one approval is recorded as before.
    client.post(reverse("owner_communication_approve", args=[comm.pk]), {"waits": "1"})
    assert owner_comms.status(comm).approvers == {w["board2"].pk}


# --- Words -------------------------------------------------------------------------------------


def test_the_sentence_about_an_unapproved_vendors_bill_names_no_number():
    from operations import vendor_onboarding

    vendor = Vendor.objects.create(name="Example Lawn", active=False)
    with (
        mock.patch.object(vendor_onboarding, "is_active", return_value=False),
        mock.patch.object(
            vendor_onboarding, "profile_of", return_value=mock.Mock(approved_at=None)
        ),
    ):
        said = vendor_onboarding.invoice_block_reason(vendor)
    assert "needs the board's approval" in said and "two" not in said


@pytest.mark.parametrize(
    ("second", "words"), [(True, "second board member"), (False, "a wait of 7 days")]
)
def test_records_past_their_time_say_todays_rule(monkeypatch, second, words):
    from documents import retention

    monkeypatch.setattr(approval_rules, "needs_second", lambda key, amount=None: second)
    monkeypatch.setattr(approval_rules, "wait_hours", lambda key: 168)
    said = retention.disposal_steps()
    assert words in said and ("second board member" in said) is second


@pytest.mark.parametrize("asked", ["How do I log out?", "logging off on my tablet"])
def test_log_out_is_read_as_sign_out(asked):
    assert "sign out" in howtos.LOG_OUT.sub("sign out", asked)


def test_an_expense_logged_outside_the_portal_is_not_signing_out():
    assert howtos.LOG_OUT.search("Who logged outside visits in the visitor log?") is None
    assert howtos.LOG_OUT.search("How do I log out-of-pocket costs?") is None


def _payments(*cents):
    return [{"amount_cents": c} for c in cents]


def test_two_bank_payments_on_their_way_are_said_as_two():
    from core.dashboard_zones import _bank_payments

    assert _bank_payments(_payments(4000)) == "A bank payment of $40.00"
    assert _bank_payments(_payments(4000, 2500)) == "2 bank payments of $65.00 together"


def test_the_opening_statement_says_the_first_charge_is_paid_automatically(monkeypatch):
    from ledger import opening_statements

    monkeypatch.setattr(
        "ledger.statement_email.autopay_line", lambda account: "Paid automatically on April 1."
    )
    lot = LotFactory()
    make_member(lots=[lot])
    today = timezone.localdate()
    asked = []
    monkeypatch.setattr(
        "payments.services.email_pay_lines", lambda **kw: asked.append(kw["has_autopay"]) or []
    )
    assert "Paid automatically on April 1." in opening_statements.email_body(lot, today)
    monkeypatch.setattr("ledger.statement_email.autopay_line", lambda account: None)
    opening_statements.email_body(lot, today)
    assert asked == [True, False]  # told to set it up only where it isn't


def test_no_how_to_pay_heading_with_nothing_under_it(client, monkeypatch):
    from ledger import go_live

    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    url = reverse("my_account")
    assert 'data-testid="how-to-pay"' in client.get(url).content.decode()
    monkeypatch.setattr("payments.services.online_payments_enabled", lambda request=None: True)
    monkeypatch.setattr(go_live, "nothing_due_words", lambda: "Nothing is due before April 1.")
    page = client.get(url).content.decode()
    if 'data-testid="first-charge-line"' in page:  # said here: then it isn't empty
        assert 'data-testid="how-to-pay"' in page
    else:
        assert 'data-testid="how-to-pay"' not in page


@pytest.mark.parametrize(
    ("script", "has"),
    [
        ("job-time.js", "This time couldn't be checked now."),
        ("unsent-files.js", "window.addEventListener('submit'"),
    ],
)
def test_the_page_scripts_say_and_ask_once(settings, script, has):
    assert has in (settings.BASE_DIR / "static" / "js" / script).read_text()
    # Its listener has to be there before app.js's, which the base page loads after the content.
    page = (settings.BASE_DIR / "templates" / "arc" / "detail.html").read_text()
    assert page.index("js/unsent-files.js") < page.index("{% block extra_body %}")
