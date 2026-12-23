"""The opening statement run (D169): one board action that previews
first (counts and a sample PDF), then sends each current owners' account its
opening statement, by email to owners who accepted email notice (D44) and as
a Paper mail statement batch for everyone else; idempotent, re-send per
account explicit, audited with counts only, owners and the manager never.
All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import Mailing
from community import services as community
from community.models import Account, ContactProfile, Person, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import carried_stage, opening_statements, services
from ledger.models import AccountingSetup, EntryKind, OpeningStatementSend

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2026-12 (test)"
TODAY = timezone.localdate


def ago(days):
    return TODAY() - datetime.timedelta(days=days)


def consent(user, yes=True):
    with system_access("t"):
        person = Person.objects.get(user=user)
        ContactProfile.objects.update_or_create(
            person=person, defaults={"electronic_notice_consent": yes}
        )


@pytest.fixture
def w():
    community.set_rule(key="dues.monthly_cents", value="4500", citation=CITE, actor=SYSTEM)
    setup = AccountingSetup.get()
    setup.opening_cash_on = ago(5)
    setup.opening_cash_cents = 100000
    setup.save()
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner_a = make_member(lots=[lot_a], email="owner-a@example.test")
    owner_b = make_member(lots=[lot_b], email="owner-b@example.test")
    consent(owner_a)  # email
    consent(owner_b, yes=False)  # paper
    services.post_charge(
        lot=lot_a,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=12000,
        description="Opening balance from the old books (test)",
        posted_on=ago(20),
        actor=SYSTEM,
    )
    board = make_member(board=True)
    services.record_payment(  # paid ahead with the old company
        lot=lot_b, amount_cents=9000, received_on=ago(20), actor=board
    )
    return {
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
    }


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def test_preview_counts_and_a_sample(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("opening_statements"))
    assert page.status_code == 200
    counts = page.context["counts"]
    assert counts["accounts"] == 2 and counts["emails"] == 1 and counts["letters"] == 1
    assert page.context["day"] == ago(5)
    sample = client.get(reverse("opening_statement_sample") + f"?day={ago(5).isoformat()}")
    assert sample.status_code == 200 and sample.content.startswith(b"%PDF")
    text = pdf_text(sample.content)
    assert "Opening statement" in text and "carried over" in text
    # Nothing was sent by looking.
    assert not OpeningStatementSend.objects.unscoped("t").exists() and not mail.outbox


def test_the_statement_says_what_was_carried_over_and_the_credit(w):
    text_a = pdf_text(opening_statements.statement_pdf(w["lot_a"], ago(5)))
    assert "Balance carried over" in text_a and "$120.00" in text_a
    assert "Next charge" in text_a and "How to pay" in text_a
    text_b = pdf_text(opening_statements.statement_pdf(w["lot_b"], ago(5)))
    assert "Paid ahead" in text_b and "$90.00" in text_b


def test_checks_paragraph_follows_the_setting(w):
    community.set_rule(key="payments.accept_checks", value="yes", citation=CITE, actor=SYSTEM)
    assert "To pay, mail a check" in pdf_text(opening_statements.statement_pdf(w["lot_a"], ago(5)))
    community.set_rule(key="payments.accept_checks", value="no", citation=CITE, actor=SYSTEM)
    assert "mail a check" not in pdf_text(opening_statements.statement_pdf(w["lot_a"], ago(5)))


def test_the_grace_line_when_one_is_set(w):
    community.set_rule(
        key="golive.grace_start", value=ago(4).isoformat(), citation=CITE, actor=SYSTEM
    )
    community.set_rule(
        key="golive.grace_end",
        value=(TODAY() + datetime.timedelta(days=40)).isoformat(),
        citation=CITE,
        actor=SYSTEM,
    )
    assert "No late fees on your opening balance" in opening_statements.email_body(
        w["lot_a"], ago(5)
    )
    assert "No late fees" in pdf_text(opening_statements.statement_pdf(w["lot_a"], ago(5)))


def test_send_emails_and_prepares_paper_once(w, client, background_worker):
    """On the worker (owner 2026-12-04): the press queues the run and the
    page shows it; the run links to the paper mailing."""
    from core.models import BackgroundRun

    client.force_login(w["board"])
    page = client.get(reverse("opening_statements"))
    mail.outbox.clear()
    with background_worker():
        r = client.post(
            reverse("opening_statements"),
            {"day": ago(5).isoformat(), "expect": page.context["fingerprint"]},
        )
    assert r.status_code == 302 and r["Location"].endswith("#send-run")
    assert [m.to for m in mail.outbox] == [["owner-a@example.test"]]
    message = mail.outbox[0]
    assert "opening statement" in message.subject.lower()
    assert message.attachments[0][0] == "opening-statement.pdf"
    mailing = Mailing.objects.unscoped("t").get(statement_period="opening")
    assert mailing.letters_count == 1 and mailing.groups[0]["lot"] == w["lot_b"].pk
    run = BackgroundRun.objects.get(kind=opening_statements.RUN)
    assert run.state == "done" and run.done == run.total == 2
    assert run.result_url == reverse("paper_mail_detail", args=[mailing.pk])
    assert "2 account(s): 1 email(s) and 1 paper letter(s)" in run.message
    assert "owner-a" not in str(run.params)  # ids and counts only
    sends = OpeningStatementSend.objects.unscoped("t")
    assert sends.count() == 2 and not sends.filter(resend=True).exists()
    ev = AuditEvent.objects.get(action="ledger.opening_statements_sent")
    assert ev.metadata["accounts"] == 2 and ev.metadata["emails"] == 1
    assert "owner-a" not in str(ev.metadata) and "Alpha" not in str(ev.metadata)
    # Running it again sends nothing: the run ends with the plain refusal.
    mail.outbox.clear()
    with background_worker():
        client.post(reverse("opening_statements"), {"day": ago(5).isoformat()})
    assert not mail.outbox and OpeningStatementSend.objects.unscoped("t").count() == 2
    again = BackgroundRun.objects.exclude(pk=run.pk).get()
    assert again.state == "failed" and "already has its opening statement" in again.error
    with pytest.raises(opening_statements.OpeningStatementError, match="already"):
        opening_statements.send(day=ago(5), actor=w["board"])


def test_the_send_is_queued_once_and_shown_while_it_runs(
    w, client, django_capture_on_commit_callbacks
):
    from unittest import mock

    from core.models import BackgroundRun

    client.force_login(w["board"])
    fp = client.get(reverse("opening_statements")).context["fingerprint"]
    data = {"day": ago(5).isoformat(), "expect": fp}
    mail.outbox.clear()
    with (
        mock.patch("core.background._defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        client.post(reverse("opening_statements"), data)
        client.post(reverse("opening_statements"), data)  # a double press
    assert BackgroundRun.objects.count() == 1 and defer.call_count == 1
    assert not mail.outbox and not OpeningStatementSend.objects.unscoped("t").exists()
    html = client.get(reverse("opening_statements")).content.decode()
    assert "data-poll=" in html and 'data-testid="opening-send"' not in html


def test_a_restart_part_way_resumes_without_a_second_email(w, client):
    from unittest import mock

    from core import background
    from core.models import BackgroundRun

    client.force_login(w["board"])
    fp = client.get(reverse("opening_statements")).context["fingerprint"]
    with mock.patch("core.background._defer"):
        client.post(reverse("opening_statements"), {"day": ago(5).isoformat(), "expect": fp})
    run = BackgroundRun.objects.get()
    mail.outbox.clear()
    with mock.patch.object(opening_statements, "statement_pdf", side_effect=RuntimeError("x")):
        assert background.execute(run.pk) == "failed"
    run.refresh_from_db()
    assert run.error == background.GENERAL_FAILURE
    assert OpeningStatementSend.objects.unscoped("t").count() == 2  # saved once
    assert not mail.outbox
    with mock.patch("core.background._defer"):
        client.post(reverse("opening_statements"), {"day": ago(5).isoformat(), "expect": fp})
    assert background.execute(run.pk) == "done"
    assert [m.to for m in mail.outbox] == [["owner-a@example.test"]]
    assert OpeningStatementSend.objects.unscoped("t").count() == 2  # not saved twice


def test_paper_batch_prints_the_opening_statement(w):
    from comms import paper_statements

    opening_statements.send(day=ago(5), actor=w["board"])
    mailing = Mailing.objects.unscoped("t").get(statement_period="opening")
    data, _pages = paper_statements.batch_pdf(mailing, duplex=False)
    text = pdf_text(data)
    assert "Opening statement as of" in text and "Paid ahead" in text
    assert paper_statements.label_of(mailing.statement_period) == "Opening statements"


def test_a_preview_that_changed_is_refused(w):
    with pytest.raises(opening_statements.OpeningStatementError, match="changed"):
        opening_statements.send(day=ago(5), expect="stale", actor=w["board"])
    assert not OpeningStatementSend.objects.unscoped("t").exists()


def test_resend_is_explicit_per_account(w, client, django_capture_on_commit_callbacks):
    opening_statements.send(day=ago(5), actor=w["board"])
    client.force_login(w["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(reverse("opening_statement_resend", args=[_account(w["lot_a"]).pk]))
    assert r.status_code == 302
    assert [m.to for m in mail.outbox] == [["owner-a@example.test"]]
    again = OpeningStatementSend.objects.unscoped("t").get(resend=True)
    assert again.day_zero == ago(5)
    ev = AuditEvent.objects.get(action="ledger.opening_statement_resent")
    assert set(ev.metadata) == {"account_id", "emails", "letters"}


def test_accounts_with_the_attorney_are_left_out(w):
    carried_stage.record(
        w["lot_a"],
        stage="attorney",
        last_notice_on=ago(30),
        citation="Old company notice log (fictional)",
        actor=w["board"],
    )
    plan = opening_statements.plan(ago(5))
    assert plan.counts()["with_attorney"] == 1
    assert [r["lot"] for r in plan.rows] == [w["lot_b"]]


def test_owners_and_the_manager_are_refused(w, client):
    account_b = _account(w["lot_b"])
    for who in (w["owner_a"], w["owner_b"], w["manager"]):
        client.force_login(who)
        assert client.get(reverse("opening_statements")).status_code == 403
        assert client.get(reverse("opening_statement_sample")).status_code == 403
        r = client.post(reverse("opening_statement_resend", args=[account_b.pk]))
        assert r.status_code in (403, 404)
        assert client.post(reverse("opening_statements"), {}).status_code == 403
    assert not OpeningStatementSend.objects.unscoped("t").exists()


def test_a_board_member_cannot_resend_their_own_homes(w):
    own = LotFactory(street_address="9 Own Way")
    member = make_member(board=True, lots=[own])
    with pytest.raises(opening_statements.OpeningStatementError):
        opening_statements.resend(_account(own), actor=member)


def test_finance_overview_and_paper_mail_link_to_it(w, client):
    client.force_login(w["board"])
    html = client.get(reverse("finance_overview")).content.decode()
    assert reverse("opening_statements") in html and "Not sent yet" in html
    html = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="opening-statements-link"' in html
    client.force_login(w["manager"])
    assert reverse("opening_statements") not in client.get(reverse("paper_mail")).content.decode()


# --- Send again: only sent accounts, never with the attorney (BUG-003) -----------------


def test_send_again_refuses_an_account_never_sent(w, client):
    client.force_login(w["board"])
    with pytest.raises(opening_statements.OpeningStatementError, match="not been sent"):
        opening_statements.resend(_account(w["lot_a"]), actor=w["board"])
    r = client.post(reverse("opening_statement_resend", args=[_account(w["lot_a"]).pk]))
    assert r.status_code == 302
    assert not OpeningStatementSend.objects.unscoped("t").exists() and not mail.outbox


def test_send_again_refuses_an_account_with_the_attorney(w, django_capture_on_commit_callbacks):
    opening_statements.send(day=ago(5), actor=w["board"])
    carried_stage.record(
        w["lot_a"],
        stage="attorney",
        last_notice_on=ago(30),
        citation="Old company notice log (fictional)",
        actor=w["board"],
    )
    mail.outbox.clear()
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(opening_statements.OpeningStatementError, match="attorney"),
    ):
        opening_statements.resend(_account(w["lot_a"]), actor=w["board"])
    assert not mail.outbox
    assert not OpeningStatementSend.objects.unscoped("t").filter(resend=True).exists()


# --- A failed email is recorded, never silently sent (BUG-004) -------------------------


@pytest.fixture
def failing_mail(monkeypatch):
    from django.core.mail import EmailMessage

    def refuse(self, fail_silently=False):
        raise OSError("mail server unreachable (test)")

    monkeypatch.setattr(EmailMessage, "send", refuse)


def test_a_failed_email_is_recorded_and_shown(
    w, client, failing_mail, django_capture_on_commit_callbacks
):
    from ledger.models import OpeningStatementEmailFailure

    with django_capture_on_commit_callbacks(execute=True):
        opening_statements.send(day=ago(5), actor=w["board"])
    failure = OpeningStatementEmailFailure.objects.unscoped("t").get()
    assert failure.failed == 1 and failure.send.account == _account(w["lot_a"])
    ev = AuditEvent.objects.get(action="ledger.opening_statement_email_failed")
    assert set(ev.metadata) == {"account_id", "send_id", "failed"}
    assert "owner-a" not in str(ev.metadata)
    assert opening_statements.status()["email_failed"] == 1
    client.force_login(w["board"])
    page = client.get(reverse("opening_statements"))
    assert page.content.decode().count('data-testid="opening-email-failed"') == 1
    assert "Email failed for 1 account" in client.get(reverse("finance_overview")).content.decode()
    # Append-only: the failure record is never changed.
    from core.append_only import AppendOnlyError

    with pytest.raises(AppendOnlyError):
        failure.failed = 0
        failure.save()


def test_sending_again_after_a_failure_clears_it(
    w, monkeypatch, failing_mail, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        opening_statements.send(day=ago(5), actor=w["board"])
    assert opening_statements.status()["email_failed"] == 1
    monkeypatch.undo()  # the mail server is back
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        opening_statements.resend(_account(w["lot_a"]), actor=w["board"])
    assert [m.to for m in mail.outbox] == [["owner-a@example.test"]]
    assert opening_statements.status()["email_failed"] == 0
    row = next(r for r in opening_statements.sent_rows() if r["lot"] == w["lot_a"])
    assert row["email_failed"] == 0 and row["sends"][0].email_failed == 1


def test_emails_that_arrive_record_no_failure(w, django_capture_on_commit_callbacks):
    from ledger.models import OpeningStatementEmailFailure

    with django_capture_on_commit_callbacks(execute=True):
        opening_statements.send(day=ago(5), actor=w["board"])
    assert len(mail.outbox) == 1
    assert not OpeningStatementEmailFailure.objects.unscoped("t").exists()
    assert opening_statements.status()["email_failed"] == 0


def test_another_recipient_or_account_is_another_run(w):
    """The preview's fingerprint keys the run: the same counts are not the same run."""

    def key():
        return opening_statements.fingerprint(opening_statements.plan(ago(5)))

    first = key()
    assert key() == first and "example.test" not in first
    w["owner_a"].email = "new-address@example.test"
    w["owner_a"].save()
    moved = key()
    assert moved != first and moved.rsplit("-", 1)[0] == first.rsplit("-", 1)[0]
    with pytest.raises(opening_statements.OpeningStatementError, match="changed"):
        opening_statements.send(day=ago(5), expect=first, actor=w["board"])


def test_a_worker_stopped_before_its_list_is_saved_starts_again(w):
    """The records and the list of what to email are saved together."""
    from unittest import mock

    from core.models import BackgroundRun
    from ledger import background_kinds

    p = opening_statements.plan(ago(5))
    with mock.patch("core.background._defer"):
        run, _new = opening_statements.queue_send(
            day=ago(5), expect=opening_statements.fingerprint(p), actor=w["board"]
        )
    with (
        mock.patch.object(BackgroundRun.objects, "filter", side_effect=RuntimeError("stopped")),
        pytest.raises(RuntimeError),
    ):
        background_kinds.opening_statements_send(run, lambda **k: None)
    assert not OpeningStatementSend.objects.unscoped("t").exists()
    assert "send_ids" not in run.params
