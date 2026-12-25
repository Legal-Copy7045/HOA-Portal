"""Mail that must arrive (D-SWEEP-MAIL, the whole-repository review's fixes):
nothing is called sent that no service took, nothing is printed twice, and a
paper copy goes to the person it is for. Fake services; fictional data only."""

from __future__ import annotations

import dataclasses
import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.urls import reverse
from django.utils import timezone

from accounts import rollout
from audit.models import AuditEvent
from comms import (
    board_digest,
    combine,
    docupost,
    inbox,
    inbox_filing,
    inbox_receive,
    inbox_ui,
    mailhold,
    mailhold_release,
    notify,
    owner_comms,
    papermail,
    postgrid,
    print_mail,
    service_send,
)
from comms import services as comms_services
from comms.models import (
    BoardDigestItem,
    CommunicationDelivery,
    DigestItem,
    HeldOutcome,
    HeldRelease,
    InboundAttachment,
    InboundAttachmentScan,
    InboxPollState,
    InboxState,
    Mailing,
    MailingEvent,
    MailingKind,
    OwnerCommunication,
    ProviderMailing,
    ProviderPiece,
    ProviderPieceEvent,
    ProviderSettlement,
    ServiceSend,
    ServiceSendStep,
    ThreadOutsideCode,
)
from comms.tests import test_inbox_receiving as receiving
from comms.tests import test_inbox_ui as ui
from comms.tests import test_mailhold_release as held
from comms.tests import test_owner_comms_083 as notices
from comms.tests.test_board_digest import _link, _mode
from comms.tests.test_inbox_receiving import setup as inbox_w  # noqa: F401
from comms.tests.test_inbox_ui import world  # noqa: F401
from comms.tests.test_mailhold_release import people, production  # noqa: F401
from comms.tests.test_print_mail import _case_copy
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401
from comms.tests.test_print_mail_docupost import _plain_letter, _quoted, d  # noqa: F401
from comms.tests.test_print_mail_partial import _everyone as _statements
from comms.tests.test_print_mail_progress import LETTERS, _everyone
from community import services as community
from community.models import ContactProfile, Ownership, Person
from community.tests.factories import days_ago, make_member
from core import background
from core.models import BackgroundRun
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.tests.test_finance_gaps import w as books_w  # noqa: F401

pytestmark = pytest.mark.django_db


# --- An owner notice's emails ----------------------------------------------------------------


@pytest.fixture
def notice(books_w):  # noqa: F811
    """A sent special assessment notice: owner 0 by email, the others on paper."""
    with mock.patch("core.background._defer") as defer:
        _sa, comm = notices._sent(books_w)
        yield {"w": books_w, "comm": comm, "defer": defer}


def _run_of(comm):
    return BackgroundRun.objects.get(
        kind="comms.owner_communication", params__contains={"communication_id": comm.pk}
    )


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _rows(comm, person):
    with system_access("t"):
        return {
            r.channel: r
            for r in CommunicationDelivery.objects.filter(communication=comm, person_id=person.pk)
        }


def _state_of(comm, person):
    """What the notice's page says about one owner."""
    rows = [p for home in owner_comms.deliveries(comm) for p in home["people"]]
    return next(p["state"] for p in rows if p["name"] == str(person))


def test_a_notice_nothing_took_is_tried_again_and_never_called_emailed(notice):
    comm, defer = notice["comm"], notice["defer"]
    person = _person(notice["w"]["owners"][0])
    run = _run_of(comm)
    with mock.patch("django.core.mail.send_mail", return_value=0):
        assert background.execute(run.pk) == BackgroundRun.State.QUEUED
    run.refresh_from_db()
    assert run.params["left"] == [person.pk] and run.done == 0 and "Emailed" not in run.message
    assert defer.call_args.kwargs == {"minutes": owner_comms.EMAIL_RETRY_MINUTES[0]}
    assert _state_of(comm, person) == "not emailed yet"
    assert background.execute(run.pk) == BackgroundRun.State.DONE  # the service is back
    run.refresh_from_db()
    assert run.message.startswith("Emailed 1 owner(s).")
    assert _state_of(comm, person) == "emailed"
    assert [m.to for m in mail.outbox] == [[notice["w"]["owners"][0].email]]
    assert "paper" not in _rows(comm, person)


def test_an_owner_never_reached_by_email_gets_the_notice_on_paper(notice):
    comm = notice["comm"]
    person = _person(notice["w"]["owners"][0])
    run = _run_of(comm)
    with mock.patch("django.core.mail.send_mail", return_value=0):
        states = [background.execute(run.pk) for _ in range(4)]
    assert states == ["queued"] * 3 + ["done"]
    run.refresh_from_db()
    assert run.message.startswith("Emailed 0 owner(s). The email service did not take")
    row = _rows(comm, person)["paper"]
    with system_access("t"):
        copy = Mailing.objects.get(pk=row.mailing_id)
    assert copy.body == comm.body and person.pk in copy.groups[0]["people"]


def test_only_the_owners_missed_are_emailed_again(notice):
    comm = notice["comm"]
    person = _person(notice["w"]["owners"][0])
    assert owner_comms.deliver_emails(comm, only=[]) == 0 and not mail.outbox
    assert owner_comms.deliver_emails(comm, only=[person.pk]) == 1 and len(mail.outbox) == 1


def test_consent_withdrawn_before_the_emails_go_means_paper(notice):
    comm = notice["comm"]
    person = _person(notice["w"]["owners"][0])
    with system_access("t"):
        ContactProfile.objects.filter(person=person).update(electronic_notice_consent=False)
    owner_comms.deliver_now(comm)
    assert not mail.outbox
    row = _rows(comm, person)["paper"]
    assert row.reason == "no_consent" and row.mailing_id
    # Somebody has to mail it: on My items, and the notice's page says so.
    assert any(str(row.mailing_id) in item.url for item in owner_comms.bounce_copy_items())
    states = {
        p["name"]: p["state"] for home in owner_comms.deliveries(comm) for p in home["people"]
    }
    assert "emailed" not in states.values()
    owner_comms.deliver_now(comm)  # once
    with system_access("t"):
        assert (
            CommunicationDelivery.objects.filter(
                communication=comm, person_id=person.pk, channel="paper"
            ).count()
            == 1
        )


@pytest.mark.parametrize("sold", [True, False])
def test_an_owner_reached_by_nothing_is_never_called_emailed(notice, sold):
    comm = notice["comm"]
    person = _person(notice["w"]["owners"][0])
    if sold:
        with system_access("t"):
            Ownership.objects.filter(person=person).update(end_date=days_ago(1))
        owner_comms.deliver_now(comm)
        owner_comms.deliver_now(comm)  # recorded once
    else:
        with (
            mock.patch("django.core.mail.send_mail", return_value=0),
            mock.patch.object(papermail, "create_mailing", side_effect=papermail.PaperMailError),
        ):
            run = _run_of(comm)
            while background.execute(run.pk) == BackgroundRun.State.QUEUED:
                pass
            run.refresh_from_db()
            assert "1 got neither" in run.message
    row = _rows(comm, person)["paper"]
    assert row.mailing_id is None
    states = {
        p["state"]
        for home in owner_comms.deliveries(comm)
        for p in home["people"]
        if p["name"] == str(person)
    }
    assert states == {
        "not reached by email",
        "no letter: no mailing address, or no longer an owner",
    }


def test_the_words_count_only_owners_who_were_emailed(notice):
    comm = notice["comm"]
    person = _person(notice["w"]["owners"][0])
    with system_access("t"):
        ContactProfile.objects.filter(person=person).update(electronic_notice_consent=False)
    run = _run_of(comm)
    background.execute(run.pk)
    run.refresh_from_db()
    assert run.message.startswith("Emailed 0 owner(s). A paper copy for 1 owner(s)")


def test_a_notice_goes_on_when_its_approver_can_no_longer_sign_in(notice):
    run = _run_of(notice["comm"])
    type(run.requested_by).objects.filter(pk=run.requested_by_id).update(is_active=False)
    assert background.execute(run.pk) == BackgroundRun.State.DONE
    assert len(mail.outbox) == 1


def test_a_restart_while_waiting_skips_nobody(notice):
    """The worker stopped after saving who is left, before it was queued again."""
    from comms import background_kinds

    run = _run_of(notice["comm"])
    BackgroundRun.objects.filter(pk=run.pk).update(done=1, total=1)
    run.refresh_from_db()
    background_kinds._keep(run, start_again=True, left=[7])
    run.refresh_from_db()
    assert run.done == 0 and run.params["left"] == [7]


def test_a_held_notice_is_not_a_failed_one(notice):
    failed = []
    with (
        mock.patch("django.core.mail.send_mail", return_value=0),
        mock.patch("comms.mailhold.held_on_purpose", return_value=True),
    ):
        assert owner_comms.deliver_emails(notice["comm"], failed=failed.append) == 1
    assert failed == []


def test_a_bounce_copy_is_a_letter_to_that_owner_not_a_co_owners(books_w):  # noqa: F811
    """Two owners of one home, two addresses: the co-owner's letter never
    counts as the bounced owner's."""
    lot = books_w["lots"][0]
    other = make_member(lots=[lot], email="co-owner@example.test")
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=_person(other),
            defaults={"mailing_address": "9 Faraway Road\nAnytown, PA 19380"},
        )
    with mock.patch("core.background._defer"):
        _sa, comm = notices._sent(books_w)
    bounced = _person(books_w["owners"][0])
    theirs = _rows(comm, _person(other))["paper"].mailing_id
    [made] = owner_comms.on_bounce(bounced.pk, f"owner_comm:{comm.pk}")
    assert made != theirs
    with system_access("t"):
        copy = Mailing.objects.get(pk=made)
    [letter] = copy.groups  # the co-owner has theirs already
    assert letter["people"] == [bounced.pk]
    assert owner_comms.on_bounce(bounced.pk, f"owner_comm:{comm.pk}") == []


def test_a_bounce_copy_does_not_need_the_approver_still_on_the_board(notice):
    from community.models import BoardSeat

    comm, w = notice["comm"], notice["w"]
    with system_access("t"):
        BoardSeat.objects.filter(person__user=w["board2"]).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1), end_reason="resigned"
        )
    [made] = owner_comms.on_bounce(_person(w["owners"][0]).pk, f"owner_comm:{comm.pk}")
    with system_access("t"):
        assert Mailing.objects.get(pk=made).created_by_id is None
    assert owner_comms.release_of(comm).released_by_id == w["board2"].pk  # who approved it


# --- The monthly statements --------------------------------------------------------------------


def _statement_run(batch=None, recipients=None, former=(), next_month=False):
    from comms import paper_statements
    from ledger import former_owners

    patches = [
        mock.patch.object(former_owners, "statement_letters", return_value=list(former)),
        mock.patch.object(paper_statements, "ready", return_value=True),
        mock.patch.object(paper_statements, "frequency", return_value=paper_statements.MONTHLY),
    ]
    if recipients is not None:
        patches.append(mock.patch.object(paper_statements, "recipients", return_value=recipients))
    today = timezone.localdate()
    for p in patches:
        p.start()
    try:
        if batch:
            paper_statements.prepare(actor=batch, on=today.replace(day=1))
        month = (today.replace(day=1) + datetime.timedelta(days=32)) if next_month else today
        pk = comms_services.mail_paper_statements(year=month.year, month=month.month)
    finally:
        for p in patches:
            p.stop()
    return OwnerCommunication.objects.unscoped("t").get(pk=pk)


def test_a_batch_staff_prepared_is_the_one_that_goes_out(books_w):  # noqa: F811
    community.set_rule(key="dues.monthly_cents", value="18500", citation="t", actor=SYSTEM)
    groups = community.paper_mail_groups(everyone=True)
    comm = _statement_run(batch=books_w["board"], recipients=groups)
    with system_access("t"):
        [batch] = Mailing.objects.all()  # no second letter to anyone
        rows = CommunicationDelivery.objects.filter(communication=comm, channel="paper")
        assert rows.count() == len(groups) and {r.mailing_id for r in rows} == {batch.pk}
    assert batch.kind == MailingKind.STATEMENT
    assert owner_comms.release_of(comm).mailing_id == batch.pk


def test_no_statement_to_mail_means_no_letter_about_one(books_w):  # noqa: F811
    comm = _statement_run(recipients=[])
    assert owner_comms.release_of(comm).mailing_id is None
    with system_access("t"):
        assert not Mailing.objects.exists()


def test_a_former_owners_statement_letter_is_on_my_items(books_w):  # noqa: F811
    """Made because the email failed, it was on nobody's list."""
    mailing = papermail.create_mailing(
        actor=SYSTEM,
        defaults=papermail.source_defaults(),
        subject="Statement (test)",
        body="Dear {owner_names},\n\nTest.",
        everyone=True,
    )
    [group, *_] = mailing.groups
    letter = (group["lot"], group["people"], mailing.pk)
    comm = _statement_run(recipients=[], former=[letter])
    # Next month's statements, run early in the same month, don't name it too (0.170.0 SIR-504).
    early = _statement_run(recipients=[], former=[letter], next_month=True)
    with system_access("t"):
        rows = CommunicationDelivery.objects.filter(mailing_id=mailing.pk)
        assert early.pk != comm.pk and {r.communication_id for r in rows} == {comm.pk}
    assert mailing.pk in owner_comms.held_mailing_ids()
    [item] = owner_comms.bounce_copy_items()
    assert str(mailing.pk) in item.url and "former owner's statement" in item.title
    papermail.record_mailed(mailing, actor=books_w["board"], mailed_on=timezone.localdate())
    assert owner_comms.bounce_copy_items() == [] and comm


# --- Board mail ---------------------------------------------------------------------------------


def test_board_mail_never_waits_for_the_weekly_summary(django_capture_on_commit_callbacks):
    board = make_member(board=True)
    with (
        mock.patch.object(notify, "_wants_digest", return_value={board.email: board}),
        django_capture_on_commit_callbacks(execute=True),
    ):
        notify.send_update([board.email], subject="Due Friday", body="b", link="/x/", board=True)
        notify.send_update([board.email], subject="An update", body="b", link="/x/")
    assert [m.subject for m in mail.outbox] == ["[Board] Due Friday"]
    assert DigestItem.objects.count() == 1


def _digest_for(user):
    _mode(user, "daily")
    BoardDigestItem.objects.create(user=user, area="Other", subject="One", link=_link("one"))


def test_a_digest_nothing_took_keeps_its_items():
    board = make_member(board=True)
    _digest_for(board)
    with (
        mock.patch.object(board_digest, "send_mail", return_value=0),
        pytest.raises(RuntimeError),
    ):
        board_digest.send_digests("daily")
    assert BoardDigestItem.objects.count() == 1
    assert board_digest.send_digests("daily") == 1 and not BoardDigestItem.objects.exists()


def test_a_digest_the_message_hold_would_keep_waits_with_its_items(production, people):  # noqa: F811
    _digest_for(people["manager"])
    assert board_digest.send_digests("daily") == 0
    assert BoardDigestItem.objects.count() == 1 and mailhold.held_count() == 0


# --- Held messages --------------------------------------------------------------------------------


def test_a_release_ends_for_good_when_the_hold_comes_back(production, people):  # noqa: F811
    """Opened again with "Send none" before the first job resumed: the
    messages the first decision chose are not sent."""
    held._send("owner.a@example.com")
    held._decide(people["board"], "all")
    first = HeldRelease.objects.get()
    mailhold.switch_on(actor=people["board"])
    held._decide(people["board"], "none")
    mail.outbox.clear()
    mailhold_release.run(first.pk)
    assert "owner.a@example.com" not in [a for m in mail.outbox for a in m.recipients()]
    assert HeldOutcome.objects.get(release=first).reason == "hold_on"


def test_a_held_docupost_letter_asks_for_its_price_and_stays_on_paper_mail(d):  # noqa: F811
    _case, _letter, mailing = _plain_letter(d)
    release = mock.Mock(decided_by=d["board"])
    content = {"mailing_id": mailing.pk, "category_id": d["postage"].pk}
    assert mailhold_release._release_paper(release, content) == ("skipped", "needs_price")
    assert "price" in mailhold_release.REASONS["needs_price"]
    assert mailing in papermail.open_mailings() and not d["dp"].sent()
    papermail.record_mailed(mailing, actor=d["board"], mailed_on=timezone.localdate())
    assert mailhold_release._release_paper(release, content) == ("skipped", "paper_refused")


# --- The print-and-mail service -------------------------------------------------------------------


def _go_live(w, settings):
    settings.POSTGRID_API_KEY = "live_sk_" + "TESTONLY0123456789"
    w["fake"].live = True


def _fail_after(w, n, answer=(503, b"{}"), *, keep=False):
    """PostGrid stops answering after ``n`` letters; ``keep``: it still takes
    the letter it does not answer for."""
    real = w["fake"].__call__

    def flaky(method, url, data, headers, timeout):
        if method == "POST" and url.endswith("/letters") and len(w["fake"].orders) >= n:
            if keep:
                real(method, url, data, headers, timeout)
            return answer
        return real(method, url, data, headers, timeout)

    postgrid.transport = flaky
    return real


def test_a_letter_the_service_never_answered_for_is_never_printed_twice(
    postgrid_w,  # noqa: F811
    settings,
):
    w = postgrid_w
    _go_live(w, settings)
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = _fail_after(w, 2, keep=True)
    last = service_send.MAX_ATTEMPTS - 1
    assert service_send.run(send.pk, attempt=last)["state"] == "failed"
    assert "did not answer for 1 letter(s)" in service_send.status(send)["words"]
    postgrid.transport = real
    kept = {order["id"] for order in w["fake"].orders.values()}
    again, made = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert made and service_send.run(again.pk)["state"] == "finished"
    row = ProviderMailing.objects.unscoped("t").get(mailing=mailing)
    pieces = ProviderPiece.objects.unscoped("t").filter(provider_mailing=row)
    third = pieces.get(group=2)
    assert third.order_id in kept and pieces.count() == LETTERS  # the letter it already had


def _failed_with_one_open(w, mailing=None):
    """A mailing whose third letter PostGrid took and never answered for."""
    mailing = mailing or _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = _fail_after(w, 2, keep=True)
    service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    postgrid.transport = real
    return mailing, service_send.end_step(send).result["unresolved"]


def test_the_key_is_carried_past_a_send_that_stops_earlier(
    postgrid_w,  # noqa: F811
    settings,
):
    w = postgrid_w
    _go_live(w, settings)
    mailing, [left] = _failed_with_one_open(w)
    second, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    with mock.patch.object(postgrid, "create_letter", side_effect=postgrid.PostGridError("auth")):
        assert service_send.run(second.pk)["state"] == "failed"
    assert service_send.end_step(second).result["unresolved"] == [left]  # its first use too
    third, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.run(third.pk)["state"] == "finished"
    row = ProviderMailing.objects.unscoped("t").get(mailing=mailing)
    piece = ProviderPiece.objects.unscoped("t").get(provider_mailing=row, group=left["group"])
    assert piece.idempotency_key == left["key"]


@pytest.mark.parametrize("answer", ["protocol", "mode"])
def test_an_answer_that_cannot_be_read_is_no_refusal(postgrid_w, answer):  # noqa: F811
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    with mock.patch.object(postgrid, "create_letter", side_effect=postgrid.PostGridError(answer)):
        service_send.run(send.pk)
    assert [r["group"] for r in service_send.end_step(send).result["unresolved"]] == [0]


def test_a_refusal_after_no_answer_is_no_refusal(postgrid_w):  # noqa: F811
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    errors = [postgrid.PostGridError("network"), postgrid.PostGridError("forbidden")]
    with mock.patch.object(postgrid, "create_letter", side_effect=errors):
        service_send.run(send.pk)
    assert len(service_send.end_step(send).result["unresolved"]) == 1


def test_another_service_is_refused_while_the_first_may_still_print(
    postgrid_w,  # noqa: F811
    settings,
):
    w = postgrid_w
    _go_live(w, settings)
    mailing, _left = _failed_with_one_open(w)
    with (
        mock.patch.object(print_mail, "provider", return_value=print_mail.DOCUPOST),
        pytest.raises(print_mail.PrintMailError, match="PostGrid never answered for 1 letter"),
    ):
        service_send._refuse_stale_keys(mailing)


def test_an_unanswered_letter_a_day_old_is_looked_up_by_a_person(
    postgrid_w,  # noqa: F811
    settings,
):
    w = postgrid_w
    _go_live(w, settings)
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    _fail_after(w, 2)
    service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    later = timezone.now() + datetime.timedelta(hours=25)
    with (
        mock.patch("comms.service_send.timezone.now", return_value=later),
        pytest.raises(print_mail.PrintMailError, match="never answered for 1 letter"),
    ):
        service_send.queue(mailing, actor=w["board"], category=w["postage"])


def test_a_refused_letter_is_simply_sent_again(postgrid_w):  # noqa: F811
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    w["fake"].fail_letter_after = 2
    assert service_send.run(send.pk)["state"] == "failed"
    end = service_send.end_step(send)
    assert end.result == {} and "did not answer" not in end.message


def _left_behind(w, settings, *, live=True):
    """A failed send whose accepted letters PostGrid did not say it canceled."""
    if live:
        _go_live(w, settings)
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    w["fake"].fail_letter_after = 2
    with mock.patch.object(postgrid, "cancel_confirmed", return_value=False):
        assert service_send.run(send.pk)["state"] == "failed"
    w["fake"].fail_letter_after = None
    return mailing, send


def test_a_letter_not_canceled_stops_the_next_send_until_someone_looked(
    postgrid_w,  # noqa: F811
    settings,
    client,
):
    w = postgrid_w
    mailing, send = _left_behind(w, settings)
    left = service_send.end_step(send).result["left"]
    assert len(left) == 2 and "has not confirmed canceling" in service_send.status(send)["words"]
    with pytest.raises(print_mail.PrintMailError, match="has not confirmed canceling"):
        service_send.queue(mailing, actor=w["board"], category=w["postage"])
    with pytest.raises(papermail.PaperMailError, match="has not confirmed canceling"):
        papermail.record_mailed(mailing, actor=w["board"], discard=True)
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "service-send-checked" in page
    checked = reverse("paper_mail_service_checked", args=[mailing.pk])
    # PostGrid itself still has them, or can't be asked: nobody can say they are gone.
    with mock.patch.object(postgrid, "still_there", return_value=True):
        client.post(checked, {"dashboard": "1", "send": send.pk})
    assert service_send.unchecked(mailing)
    down = postgrid.PostGridError("network")
    with mock.patch.object(postgrid, "still_there", side_effect=down):
        client.post(checked, {"dashboard": "1", "send": send.pk})
    assert service_send.unchecked(mailing)
    with mock.patch.object(postgrid, "still_there", return_value=False):
        client.post(checked, {"dashboard": "1", "send": send.pk})
    assert service_send.unchecked(mailing) is None
    event = AuditEvent.objects.get(action="mailing.service_send_checked")
    assert event.actor == w["board"] and event.metadata["left"] == 2
    assert service_send.queue(mailing, actor=w["board"], category=w["postage"])[1]


def test_after_the_dashboard_was_checked_every_letter_is_a_new_one(postgrid_w, settings):  # noqa: F811
    """The person canceled what was there: an earlier key would answer with it."""
    w = postgrid_w
    _go_live(w, settings)
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = _fail_after(w, 2, keep=True)
    with mock.patch.object(postgrid, "cancel_confirmed", return_value=False):
        service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    postgrid.transport = real
    result = service_send.end_step(send).result
    assert result["left"] and result["unresolved"] and result["lost"] == [3]
    assert "asks for the same letters" not in service_send.status(send)["words"]
    assert "check its dashboard" in combine.why_not(mailing)
    before = {order["id"] for order in w["fake"].orders.values()}
    with mock.patch.object(postgrid, "still_there", return_value=False):
        service_send.mark_checked(mailing, actor=w["board"])
    again, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.run(again.pk)["state"] == "finished"
    row = ProviderMailing.objects.unscoped("t").get(mailing=mailing)
    sent = ProviderPiece.objects.unscoped("t").filter(provider_mailing=row)
    assert sent.count() == LETTERS and not {p.order_id for p in sent} & before


def test_a_canceled_letter_is_never_counted_as_sent(postgrid_w, settings):  # noqa: F811
    w = postgrid_w
    assert combine.why_not(_failed_with_one_open(w)[0]) == ""  # a test letter is never printed
    _go_live(w, settings)
    w["fake"].orders.clear()
    again = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Pool closing",
        body="The pool closes Sunday.",
        everyone=True,
        lot_id=None,
    )
    mailing, _left = _failed_with_one_open(w, again)
    assert "still print" in combine.why_not(mailing)
    for order in w["fake"].orders.values():  # canceled on the dashboard, nothing said here
        order["status"] = "cancelled"
    second, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.run(second.pk)["state"] == "failed"
    third, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.run(third.pk)["state"] == "finished"


def test_an_unanswered_letter_is_looked_up_before_the_mailing_is_closed(
    postgrid_w,  # noqa: F811
    settings,
    client,
):
    """Marked not sent and prepared again it would get a new key, so a second letter."""
    w = postgrid_w
    _go_live(w, settings)
    mailing, _left = _failed_with_one_open(w)
    with pytest.raises(papermail.PaperMailError, match="answer about letter 3 was lost"):
        papermail.record_mailed(mailing, actor=w["board"], discard=True)
    client.force_login(w["board"])
    page = reverse("paper_mail_detail", args=[mailing.pk])
    assert "service-send-checked" in client.get(page).content.decode()
    # The page keeps saying so after a day, when a failed send's panel goes away.
    later = timezone.now() + datetime.timedelta(hours=30)
    with mock.patch("comms.service_send.timezone.now", return_value=later):
        assert service_send.panel(mailing)["check"]["lost"] == [3]
    checked = reverse("paper_mail_service_checked", args=[mailing.pk])
    client.post(checked, {"dashboard": "1", "send": "0"})  # not what the page said
    assert service_send.unanswered(mailing)
    with mock.patch.object(print_mail, "provider", return_value=print_mail.SELF):
        assert "service-send-checked" in client.get(page).content.decode()
    looked = service_send.to_check(mailing)["send"].pk
    client.post(checked, {"dashboard": "1", "send": looked})
    assert service_send.to_check(mailing) is None and not service_send.unanswered(mailing)
    event = AuditEvent.objects.get(action="mailing.service_send_checked")
    assert event.metadata["lost"] == 1
    papermail.record_mailed(mailing, actor=w["board"], discard=True)


def test_a_mailing_being_sent_is_not_called_checked(postgrid_w, settings):  # noqa: F811
    w = postgrid_w
    _go_live(w, settings)
    mailing, _left = _failed_with_one_open(w)
    service_send.queue(mailing, actor=w["board"], category=w["postage"])
    with pytest.raises(print_mail.PrintMailError, match="being sent now"):
        service_send.mark_checked(mailing, actor=w["board"])


def test_nobody_checks_the_dashboard_for_their_own_matter(postgrid_w, settings):  # noqa: F811
    w = postgrid_w
    mailing, _send = _left_behind(w, settings)
    own = print_mail.PrintMailError("This is your own matter.")
    with (
        mock.patch.object(print_mail, "refuse_own", side_effect=own) as asked,
        pytest.raises(print_mail.PrintMailError, match="own matter"),
    ):
        service_send.mark_checked(mailing, actor=w["board"])
    assert asked.call_args.kwargs["action"] == "service_checked"
    assert service_send.unchecked(mailing)


def test_a_test_letter_without_an_answer_never_holds_up_the_real_ones(
    postgrid_w,  # noqa: F811
    settings,
):
    w = postgrid_w
    mailing, [test] = _failed_with_one_open(w)
    assert test["live"] is False and service_send.to_check(mailing) is None
    _go_live(w, settings)
    w["fake"].orders.clear()
    later = timezone.now() + datetime.timedelta(hours=30)
    with mock.patch("comms.service_send.timezone.now", return_value=later):
        service_send._refuse_stale_keys(mailing)
    _mailing, [real] = _failed_with_one_open(w, mailing)
    assert real["live"] is True and real["key"] != test["key"]
    assert service_send.unanswered(mailing)


def test_a_test_send_never_settles_a_real_letter_without_an_answer(
    postgrid_w,  # noqa: F811
    settings,
):
    w = postgrid_w
    test_key = settings.POSTGRID_API_KEY
    _go_live(w, settings)
    mailing, _left = _failed_with_one_open(w)
    settings.POSTGRID_API_KEY = test_key
    with pytest.raises(print_mail.PrintMailError, match="never answered for 1 letter"):
        service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.unanswered(mailing)


def test_a_send_that_stood_still_for_a_day_never_asks_again(postgrid_w, settings):  # noqa: F811
    """PostGrid keeps a letter's key for a day: after that it would print a second one."""
    w = postgrid_w
    _go_live(w, settings)
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = _fail_after(w, 2, keep=True)
    with pytest.raises(service_send.SendInterrupted):
        service_send.run(send.pk, attempt=0)
    postgrid.transport = real
    taken = len(w["fake"].orders)
    later = timezone.now() + datetime.timedelta(hours=26)
    with mock.patch("comms.service_send.timezone.now", return_value=later):
        assert service_send.run(send.pk, attempt=1)["state"] == "failed"
        with pytest.raises(print_mail.PrintMailError, match="more than a day ago"):
            service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert len(w["fake"].orders) == taken
    assert service_send.to_check(mailing)["lost"] == [3]


def test_a_notices_cost_is_charged_when_the_send_stopped_right_after_it(
    postgrid_w,  # noqa: F811
    settings,
):
    from comms.tests.test_print_mail import _rule
    from ledger.models import CollectionMailingCost

    w = postgrid_w
    _go_live(w, settings)
    _rule(w)
    _case, letter, mailing = _case_copy(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    with (  # the worker is stopped between the two steps
        mock.patch.object(print_mail, "charge_notice", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        service_send.run(send.pk)
    costs = CollectionMailingCost.objects.unscoped("t").filter(letter=letter)
    assert not costs.exists()
    result = service_send.run(send.pk)
    row = ProviderMailing.objects.unscoped("t").get(mailing=mailing)
    assert result["charged_cents"] == row.estimated_cents == costs.get().amount_cents
    assert print_mail.charge_notice(row, actor=w["board"]) == (row.estimated_cents, "")  # once
    assert costs.count() == 1


def test_a_docupost_letter_canceled_there_is_not_taken_for_a_new_one(d):  # noqa: F811
    _case, _letter, mailing = _plain_letter(d)
    real = docupost.transport

    def lost(method, url, data, headers, timeout):
        answer = real(method, url, data, headers, timeout)
        return (503, b"{}") if method == "POST" and url.endswith("/letters") else answer

    def press():
        send, _ = service_send.queue(
            mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing)
        )
        return service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1), send

    docupost.transport = lost
    assert press()[0]["state"] == "failed"
    docupost.transport = real
    (first,) = d["dp"].letters
    d["dp"].letters[first]["status"] = "canceled"  # on DocuPost's dashboard
    out, send = press()
    assert out["state"] == "failed" and "already canceled" in service_send.status(send)["words"]
    assert press()[0]["state"] == "finished"
    with system_access("t"):
        assert ProviderPiece.objects.get().order_id != first


def test_a_docupost_letter_perhaps_mailed_is_looked_up_first(d):  # noqa: F811
    """DocuPost failed it without knowing whether it went out."""
    _case, _letter, mailing = _plain_letter(d)
    kwargs = {"actor": d["board"], "category": d["postage"]}
    send, _ = service_send.queue(mailing, quoted_cents=_quoted(mailing), **kwargs)
    real = docupost.create_letter

    def uncertain(**asked):
        piece = real(**asked)
        return dataclasses.replace(piece, status="failed", error_code=docupost.UNCERTAIN)

    with mock.patch.object(docupost, "create_letter", side_effect=uncertain):
        assert service_send.run(send.pk)["state"] == "failed"
    assert "could not confirm whether" in service_send.status(send)["words"]
    with pytest.raises(print_mail.PrintMailError, match="has not confirmed canceling"):
        service_send.queue(mailing, quoted_cents=_quoted(mailing), **kwargs)


def test_a_key_changed_from_test_to_live_stops_the_send(postgrid_w, settings):  # noqa: F811
    """A letter first asked for with the test key is never taken for a test one later."""
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = _fail_after(w, 2)
    with pytest.raises(service_send.SendInterrupted):
        service_send.run(send.pk, attempt=0)
    postgrid.transport = real
    _go_live(w, settings)
    taken = len(w["fake"].orders)
    assert service_send.run(send.pk, attempt=1)["state"] == "failed"
    assert len(w["fake"].orders) == taken
    words = service_send.status(send)["words"]
    assert "between test and live" in words and "I checked" not in words
    assert service_send.queue(mailing, actor=w["board"], category=w["postage"])[1]


def test_the_check_is_offered_after_choosing_to_print(postgrid_w, settings, client):  # noqa: F811
    w = postgrid_w
    mailing, _send = _left_behind(w, settings)
    client.force_login(w["board"])
    with mock.patch.object(print_mail, "provider", return_value=print_mail.SELF):
        page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert page.count("service-send-checked") == 1
    assert "print and mail every other letter" in page


def test_too_many_requests_is_a_plain_refusal(postgrid_w):  # noqa: F811
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    slow = postgrid.PostGridError("rate_limited")
    with mock.patch.object(postgrid, "create_letter", side_effect=slow):
        service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    assert service_send.end_step(send).result == {}


def test_an_owner_cannot_say_the_dashboard_was_checked(postgrid_w, settings, client):  # noqa: F811
    w = postgrid_w
    mailing, _send = _left_behind(w, settings)
    with pytest.raises(PermissionDenied):
        service_send.mark_checked(mailing, actor=w["owner_a"])
    client.force_login(w["owner_a"])
    url = reverse("paper_mail_service_checked", args=[mailing.pk])
    assert client.post(url, {"dashboard": "1"}).status_code in (403, 404)
    assert service_send.unchecked(mailing)


def test_a_test_letter_left_behind_is_nothing_to_look_for(postgrid_w, settings):  # noqa: F811
    mailing, send = _left_behind(postgrid_w, settings, live=False)
    assert service_send.end_step(send).result == {} and service_send.unchecked(mailing) is None


def test_a_letter_in_the_wrong_mode_is_canceled_and_its_key_not_used_again(postgrid_w):  # noqa: F811
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    real = postgrid.create_letter

    def live_answer(**kwargs):
        return dataclasses.replace(real(**kwargs), live=True)

    with (  # a test key answered as live
        mock.patch.object(postgrid, "create_letter", side_effect=live_answer),
        mock.patch.object(postgrid, "cancel_confirmed", return_value=False),
    ):
        assert service_send.run(send.pk)["state"] == "failed"
    result = service_send.end_step(send).result
    assert len(result["left"]) == 1 and "unresolved" not in result  # it would be mailed


def test_a_click2mail_letter_caught_in_between_is_looked_up_before_the_next_send(
    postgrid_w,  # noqa: F811
):
    w = postgrid_w
    mailing = _everyone(w)
    with system_access("t"):
        other = ServiceSend.objects.create(
            mailing=mailing,
            provider=print_mail.CLICK2MAIL,
            category=w["postage"],
            requested_by=w["board"],
            token="t" * 32,
        )
        ServiceSendStep.objects.create(send=other, kind="started", group=1, copy="regular")
    service_send._fail(other, "Stopped.", None)
    assert service_send.unchecked(mailing)["lost"] == [2]
    service_send.mark_checked(mailing, actor=w["board"])
    assert service_send.unchecked(mailing) is None


def test_a_letter_already_taken_is_kept_when_its_address_becomes_unreadable(
    postgrid_w,  # noqa: F811
):
    from community.models import Lot

    w = postgrid_w
    _lot, mailing = _statements(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    planned = [p.group for p in print_mail.plan(mailing).pieces]
    real = _fail_after(w, 1)
    with pytest.raises(service_send.SendInterrupted):
        service_send.run(send.pk, attempt=0)
    postgrid.transport = real
    letters = {x["index"]: x for x in papermail.letters(mailing)}
    with system_access("t"):
        Lot.objects.filter(pk=letters[planned[0]]["lot"].pk).update(
            street_address="100 Makebelieve Creek Drive"
        )
    out = service_send.run(send.pk, attempt=1)
    assert out["state"] == "finished" and out["pieces"] == len(planned)
    assert planned[0] not in [x["index"] for x in print_mail.skipped_letters(mailing)]


def test_an_invitation_asked_for_again_has_the_same_code():
    with rollout.code_for("key-1"):
        first, second = rollout._letter_code(), rollout._letter_code()
    with rollout.code_for("key-2"):
        other = rollout._letter_code()
    assert first == second != other and len(first) == rollout.CODE_LENGTH
    assert set(first) <= set(rollout.CODE_ALPHABET)
    assert rollout._letter_code() != rollout._letter_code()  # outside a send: random


def _two_letters(d):  # noqa: F811
    return papermail.create_mailing(
        actor=d["board"],
        defaults=papermail.source_defaults(),
        subject="A notice (test)",
        body="Dear {owner_names},\n\nTest.",
        everyone=True,
    )


def _sent_docupost(d, mailing):  # noqa: F811
    print_mail.send(mailing, actor=d["board"], category=d["postage"], quoted_cents=_quoted(mailing))


def test_a_notice_not_sent_to_everyone_is_not_marked_mailed(d):  # noqa: F811
    mailing = _two_letters(d)
    _sent_docupost(d, mailing)
    failed = next(iter(d["dp"].letters.values()))
    d["dp"].accept_all()
    failed.update({"status": "failed", "cost": None, "error": {"code": "x", "message": "x"}})
    failed.pop("delivery", None)
    print_mail.poll()
    settlement = ProviderSettlement.objects.unscoped("t").get()
    assert settlement.failed_pieces == 1 and settlement.live_pieces >= 1 and settlement.invoice
    events = MailingEvent.objects.unscoped("t").filter(mailing=mailing)
    assert not events.exists()
    piece = ProviderPieceEvent.objects.unscoped("t").get(field="error").piece
    print_mail.mark_checked(piece, actor=d["board"])  # printed and mailed by hand
    assert events.get().kind == "mailed"


@pytest.mark.parametrize("status", ["failed", "canceled"])
def test_a_letter_dealt_with_before_the_settlement_completes_the_notice(d, status):  # noqa: F811
    mailing = _two_letters(d)
    _sent_docupost(d, mailing)
    first, *others = d["dp"].letters.values()
    first.update({"status": status, "cost": None})
    print_mail.poll()
    piece = ProviderPieceEvent.objects.unscoped("t").get(field="error").piece
    assert print_mail.completes_notice(piece)
    print_mail.mark_checked(piece, actor=d["board"])
    events = MailingEvent.objects.unscoped("t").filter(mailing=mailing)
    assert not events.exists() and others  # the others are still on their way
    d["dp"].accept_all()
    first.update({"status": status, "cost": None})
    print_mail.poll()
    assert events.get().kind == "mailed"


def _none_sent(d, mailing, status="failed"):  # noqa: F811
    _sent_docupost(d, mailing)
    for letter in d["dp"].letters.values():
        letter.update({"status": status, "cost": None})
    print_mail.poll()
    with system_access("t"):
        return list(ProviderPiece.objects.filter(provider_mailing__mailing=mailing))


@pytest.mark.parametrize("status", ["failed", "canceled"])
def test_a_notice_none_of_which_was_sent_is_marked_mailed_by_hand(d, client, status):  # noqa: F811
    mailing = _two_letters(d)
    pieces = _none_sent(d, mailing, status)
    assert ProviderSettlement.objects.unscoped("t").get().live_pieces == 0
    events = MailingEvent.objects.unscoped("t").filter(mailing=mailing)
    for piece in pieces:
        assert not events.exists()
        print_mail.mark_checked(piece, actor=d["board"])
    assert events.get().kind == "mailed"
    # What the letters' rows say stays true once the notice is closed.
    row = ProviderMailing.objects.unscoped("t").get(mailing=mailing)
    assert all(r["by_hand"] and not r["completes"] for r in print_mail.piece_rows(row))
    client.force_login(d["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert page.count(">Mailed by hand</span>") == len(pieces) and ">Seen</span>" not in page


def test_statements_none_of_which_were_sent_can_still_be_closed(d, client):  # noqa: F811
    with mock.patch.object(print_mail, "partial_ok", return_value=True):
        mailing = _two_letters(d)
        pieces = _none_sent(d, mailing)
        for piece in pieces:
            print_mail.mark_checked(piece, actor=d["board"])  # seen, not mailed
        events = MailingEvent.objects.unscoped("t").filter(mailing=mailing)
        assert not events.exists()
        client.force_login(d["board"])
        page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
        assert 'data-testid="none-sent"' in page
        client.post(
            reverse("paper_mail_mark", args=[mailing.pk]), {"mailed_on": timezone.localdate()}
        )
        assert events.get().kind == "mailed"


def test_completing_ones_own_matter_is_refused(d):  # noqa: F811
    mailing = _two_letters(d)
    _sent_docupost(d, mailing)
    first = next(iter(d["dp"].letters.values()))
    first.update({"status": "failed", "cost": None})
    print_mail.poll()
    piece = ProviderPieceEvent.objects.unscoped("t").get(field="error").piece
    refusal = print_mail.PrintMailError("Your own matter.")
    with (
        mock.patch.object(print_mail, "refuse_own", side_effect=refusal) as rule,
        pytest.raises(print_mail.PrintMailError, match="own matter"),
    ):
        print_mail.mark_checked(piece, actor=d["board"])
    assert rule.call_args.kwargs["action"] == "mark_mailed"
    assert not ProviderPieceEvent.objects.unscoped("t").filter(field="checked").exists()


def test_a_sender_who_left_the_board_does_not_stop_the_records(d):  # noqa: F811
    from community.models import BoardSeat

    mailing = _two_letters(d)
    _sent_docupost(d, mailing)
    d["dp"].accept_all()
    with system_access("t"):
        BoardSeat.objects.filter(person__user=d["board"]).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1), end_reason="resigned"
        )
    assert print_mail.poll()["settled"] == 1
    invoice = ProviderSettlement.objects.unscoped("t").get().invoice
    event = MailingEvent.objects.unscoped("t").get(mailing=mailing)
    assert event.kind == "mailed" and event.recorded_by_id == d["board"].pk
    assert invoice.entered_by_id == d["board"].pk  # they still never approve it
    entered = AuditEvent.objects.get(action="invoice.entered", target_id=str(invoice.pk))
    assert entered.actor_id is None  # the portal recorded it


def test_one_mailing_that_cannot_settle_never_stops_the_next(d):  # noqa: F811
    for _ in range(2):
        _sent_docupost(d, _two_letters(d))
    d["dp"].accept_all()
    real = print_mail.settle
    calls = []

    def once(row):
        calls.append(row.pk)
        if len(calls) == 1:
            raise RuntimeError("books closed")
        return real(row)

    with mock.patch.object(print_mail, "settle", side_effect=once):
        assert print_mail.poll()["settled"] == 1
    assert len(calls) == 2


def test_a_case_letter_keeps_the_account_it_is_about(postgrid_w):  # noqa: F811
    """Prepared before a sale and printed after it: the seller's amount and
    account number, never the buyer's."""
    from community.models import Account
    from ledger.accounts import current_account_id

    w = postgrid_w
    _case, _letter, mailing = _case_copy(w)
    account = mailing.groups[0]["account"]
    assert account == current_account_id(w["lot_a"].pk)
    with time_machine.travel(timezone.now() + datetime.timedelta(days=5)):
        before = papermail.letter_values(papermail.letters(mailing)[0], mailing)
        community.transfer_lot(
            lot=w["lot_a"],
            new_owners=[make_member(email="buyer@example.test").person],
            transfer_date=timezone.localdate(),
            actor=w["board"],
        )
        assert current_account_id(w["lot_a"].pk) != account
        after = papermail.letter_values(papermail.letters(mailing)[0], mailing)
        # Prepared before letters named their account: the one open on its date.
        older = {**papermail.letters(mailing)[0], "account": None}
        assert papermail.letter_values(older, mailing)["amount"] == "$200.00"
    number = Account.objects.unscoped("t").get(pk=account).number
    assert after["account_number"] == before["account_number"] == number
    assert after["amount"] == before["amount"] == "$200.00"
    with (
        time_machine.travel(timezone.now() + datetime.timedelta(days=6)),
        pytest.raises(papermail.PaperMailError, match="sold since this case"),
    ):
        papermail.prepare_case_copy(_letter, actor=w["board"])


# --- The Inbox ---------------------------------------------------------------


def test_a_storage_failure_stops_the_read_and_the_email_is_read_next_time(
    inbox_w,  # noqa: F811
    monkeypatch,
):
    from comms import inbox_reader

    real = inbox_receive.store
    broken = {"with": inbox_receive.StorageDown("disk")}

    def store(parsed, raw, *args, **kwargs):
        if broken["with"] is not None and parsed.message_id == "second@x":
            raise broken["with"]
        return real(parsed, raw, *args, **kwargs)

    monkeypatch.setattr(inbox_receive, "store", store)
    box = receiving.FakeMailbox()
    for name in ("first", "second", "third"):
        box.deliver(receiving.raw_email(to=receiving.REPLY, message_id=f"<{name}@x>"))
    for error in (inbox_receive.StorageDown("disk"), OperationalError("gone")):
        broken["with"] = error
        result = inbox_reader.poll(factory=box.factory())
        assert result["state"] == "failed" and result["code"] == "storage"
        assert InboxPollState.get().last_uid == 1
    ok, words = inbox_reader.health()
    assert "could not save an email" in words or ok
    broken["with"] = None
    result = inbox_reader.poll(factory=box.factory())
    assert result["state"] == "ok" and result["imported"] == 2
    assert InboxPollState.get().last_uid == 3


def test_every_failure_of_the_file_store_is_the_stores_not_the_emails(inbox_w):  # noqa: F811
    from botocore.exceptions import ClientError

    field = mock.Mock()
    field.save.side_effect = ClientError({"Error": {"Code": "503"}}, "PutObject")  # no OSError
    with pytest.raises(inbox_receive.StorageDown):
        inbox_receive._store(field, "original", b"x")
    # Removing what was written already fails too: it never replaces that error.
    down = ClientError({"Error": {"Code": "503"}}, "HeadObject")
    with mock.patch.object(inbox_receive.default_storage, "exists", side_effect=down):
        assert inbox_receive._delete_file("inbox/x") is False


def test_a_damaged_office_file_is_refused_and_never_stops_the_inbox():
    """What the archive library raises for a damaged member is no storage failure."""
    import bz2
    import io
    import zipfile

    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents.validation import UploadRejected, check_upload

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_BZIP2) as z:
        z.writestr("[Content_Types].xml", "<Types/>" * 400)
        z.writestr("word/document.xml", "<w/>")
    data = bytearray(out.getvalue())
    at = data.index(bz2.compress(b"")[:4])
    data[at + 10 : at + 30] = b"\0" * 20
    with pytest.raises(UploadRejected):
        check_upload(SimpleUploadedFile("letter.docx", bytes(data)), allowed={"docx"})


def test_files_scanned_again_never_hide_the_ones_still_waiting(inbox_w, monkeypatch):  # noqa: F811
    from documents import scanning
    from documents.models import ScanResult

    monkeypatch.setattr(scanning, "scan", lambda f: scanning.ScanOutcome(ScanResult.ERROR, "clamd"))
    for i in range(5):
        raw = receiving._with_attachment("fence.png", "image/png", receiving.PNG)
        receiving.receive(raw.replace(b"Message-ID: <", b"Message-ID: <%d" % i, 1))
    waiting = InboundAttachment.objects.unscoped("t").filter(scan_result=ScanResult.ERROR)
    count = waiting.count()
    assert count >= 2
    monkeypatch.setattr(scanning, "scan", lambda f: scanning.ScanOutcome(ScanResult.CLEAN, "clamd"))
    assert [inbox_receive.rescan_waiting(limit=1) for _ in range(count + 1)] == [1] * count + [0]
    scans = InboundAttachmentScan.objects.unscoped("t")
    assert scans.filter(result=ScanResult.CLEAN).count() == count


def test_an_email_filed_under_an_item_is_a_record(world):  # noqa: F811
    from comms.models import InboxAction, InboxActionKind

    email = ui.mail()
    assert inbox_receive.deletable(email)
    InboxAction.objects.create(
        email=email, kind=InboxActionKind.FILE_UNDER, actor=world["board"], state=InboxState.FILED
    )
    assert not inbox_receive.deletable(email)


def test_deleting_junk_waits_its_turn_and_looks_again(world):  # noqa: F811
    """The email became part of a thread between the page and the delete."""
    from comms.models import InboxAction, InboxActionKind

    email = ui.mail()

    def meanwhile(pk):
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.ADD_TO_ITEM,
            actor=world["board2"],
            state=InboxState.ON_THREAD,
        )

    with (
        mock.patch("comms.inbox_staff_reply._lock", side_effect=meanwhile),
        pytest.raises(inbox.InboxError, match="already on a thread"),
    ):
        inbox_receive.delete_junk(email, world["board"])
    assert not InboxAction.objects.unscoped("t").filter(kind=InboxActionKind.DELETE_JUNK).exists()


def test_one_email_makes_one_item(world):  # noqa: F811
    from operations.models import OwnerRequest

    email = ui.mail(sender="pat@owners.example", people=[world["person_a"]])
    data = {
        "person": world["person_a"].pk,
        "lot": world["lot_a"].pk,
        "subject": "Fence",
        "description": "The fence is down.",
    }
    assert not inbox_ui.on_an_item(email)
    inbox_ui.make_new_item(email, "request", world["board"], data=data)
    assert inbox_ui.on_an_item(email)  # what the page offers follows it
    with pytest.raises(inbox_ui.InboxUIError, match="already part of an item"):
        inbox_ui.make_new_item(email, "request", world["manager"], data=data)
    assert OwnerRequest.objects.unscoped("t").count() == 1


def test_filing_takes_the_same_lock_as_delete(world):  # noqa: F811
    email = ui.mail()
    with mock.patch("comms.inbox_staff_reply._lock") as lock:
        inbox_filing._to_related(
            email, world["board"], "event", mock.Mock(pk=1, spec=["pk"]), request=None
        )
    lock.assert_called_once_with(email.pk)


# --- Threads ---------------------------------------------------------------


def test_adding_people_to_a_thread_goes_one_reply_at_a_time(inbox_w):  # noqa: F811
    from comms import thread_people
    from comms.models import ThreadParticipant

    w = inbox_w
    order = []
    real_lock, real_add = thread_people.lock, thread_people._add_participant
    with (
        mock.patch.object(
            thread_people, "lock", side_effect=lambda *a: (order.append(a), real_lock(*a))
        ),
        mock.patch.object(
            thread_people,
            "_add_participant",
            side_effect=lambda *a: (order.append("add"), real_add(*a))[1],
        ),
    ):
        for _ in range(2):
            thread_people.reply(
                "request",
                w["req"],
                body="Hello",
                person_ids=[w["other"].person.pk],
                outside_text="neighbor@mail.example",
                confirm_outside=True,
                actor=w["board"],
            )
    one = [
        (ThreadParticipant, f"request:{w['req'].pk}"),
        (ThreadOutsideCode, f"by:{w['board'].pk}"),
        "add",
    ]
    assert order == one * 2
    with system_access("t"):
        assert ThreadParticipant.objects.count() == 1 and ThreadOutsideCode.objects.count() == 1
