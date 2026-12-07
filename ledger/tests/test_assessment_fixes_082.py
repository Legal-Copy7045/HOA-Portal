"""B082 (owner bug reports 2026-12-07).

1. Sending a special assessment's owner notice emailed the owners who take
   notices by email but only *counted* the others: no paper mailing was
   prepared. The notice now prepares one mailing on Paper mail (once, in the
   same transaction as the notice record) for every owner who gets paper.
2. My account's upcoming charges stopped three months ahead, so a levied
   assessment due later did not show, and nothing said whether autopay pays
   it. Every installment not posted yet is listed now, the credit is drawn
   down over everything in date order, and the dashboard's next payment
   counts an installment due before the next monthly charge.
"""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from comms import papermail
from comms.models import Mailing, MailingAudience
from community import services as community
from community.models import ContactProfile, Person
from core import background
from core.models import BackgroundRun
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger import special_assessments as sa_service
from ledger.models import LedgerEntry
from ledger.models_finance_gaps import SpecialAssessmentNotice
from ledger.tests.test_finance_gaps import w  # noqa: F401

pytestmark = pytest.mark.django_db

# A fixed day so the dates below never cross a month on a slow run.
NOW = datetime.datetime(2026, 12, 7, 15, tzinfo=datetime.UTC)
DAY = datetime.date(2026, 12, 7)
DUES = 18_500


@pytest.fixture(autouse=True)
def _today():
    with time_machine.travel(NOW, tick=False):
        yield


def _dues():
    for key, value in (("dues.monthly_cents", str(DUES)), ("dues.due_day", "1")):
        community.set_rule(key=key, value=value, citation="Declaration §8 (test)", actor=SYSTEM)


def _consent(*users):
    with system_access("t"):
        for user in users:
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=user), defaults={"electronic_notice_consent": True}
            )


def _levy(w, dates, total=40_000):  # noqa: F811
    return sa_service.levy(
        title="Pond dredging",
        purpose="Dredge the pond",
        total_cents=total,
        due_dates=dates,
        resolution_ref="Resolution 2026-20",
        actor=w["board"],
    )


def _mailings():
    with system_access("t"):
        return list(Mailing.objects.order_by("id"))


# --- 1. The paper copy is queued with the notice -------------------------------------------


def test_notice_queues_the_paper_mailing_once(w):  # noqa: F811
    _consent(w["owners"][0])  # the others (and the board member's home) get paper
    sa = _levy(w, [DAY + datetime.timedelta(days=10)])
    with mock.patch("django.db.transaction.on_commit", lambda fn: fn()):
        result = sa_service.send_notice(sa, actor=w["board"])
    assert result["emailed"] == 1 and result["paper"] >= 2
    [mailing] = _mailings()
    notice = SpecialAssessmentNotice.objects.get(assessment=sa)
    assert notice.mailing_id == mailing.pk == result["mailing_id"]
    assert mailing.audience == MailingAudience.PAPER
    assert "Pond dredging" in mailing.subject and "[" not in mailing.subject
    assert "Dredge the pond" in mailing.body and "\n-- \n" not in mailing.body
    lots = {g["lot"] for g in mailing.groups}
    assert w["lots"][0].pk not in lots  # agreed to email: no letter
    assert {w["lots"][1].pk, w["lots"][2].pk} <= lots
    # Waiting where the board and manager find mailings (Paper mail, My items).
    assert mailing in papermail.open_mailings()
    # Pressed again: refused, and no second mailing or email.
    sent = len(mail.outbox)
    with pytest.raises(sa_service.SpecialAssessmentError):
        sa_service.send_notice(sa, actor=w["board"])
    assert len(_mailings()) == 1 and len(mail.outbox) == sent
    assert SpecialAssessmentNotice.objects.count() == 1


def test_nobody_on_paper_means_no_mailing(w):  # noqa: F811
    _consent(*w["owners"], w["board_owner"])
    sa = _levy(w, [DAY + datetime.timedelta(days=10)])
    result = sa_service.send_notice(sa, actor=w["board"], on_worker=True)
    assert result["paper"] == 0 and result["mailing_id"] is None
    assert _mailings() == []
    assert SpecialAssessmentNotice.objects.get(assessment=sa).mailing_id is None


def test_the_worker_run_queues_one_mailing_even_when_it_resumes(client, w):  # noqa: F811
    _consent(w["owners"][0])
    sa = _levy(w, [DAY + datetime.timedelta(days=10)])
    client.force_login(w["board"])
    url = reverse("special_assessment_action", args=[sa.pk, "notice"])
    with mock.patch("core.background._defer"):
        client.post(url)
    run = BackgroundRun.objects.get()
    with mock.patch("django.core.mail.send_mail", side_effect=ConnectionError("relay")):
        assert background.execute(run.pk) == "failed"
    with mock.patch("core.background._defer"):
        client.post(url)  # pressed again to finish
    assert background.execute(run.pk) == "done"
    run.refresh_from_db()
    assert "waiting on Paper mail" in run.message
    [mailing] = _mailings()
    assert SpecialAssessmentNotice.objects.get(assessment=sa).mailing_id == mailing.pk
    # The detail page links the board to it.
    page = client.get(reverse("special_assessment_detail", args=[sa.pk])).content.decode()
    assert reverse("paper_mail_detail", args=[mailing.pk]) in page


def test_audit_unchanged_and_without_personal_data(w):  # noqa: F811
    sa = _levy(w, [DAY + datetime.timedelta(days=10)])
    sa_service.send_notice(sa, actor=w["board"], on_worker=True)
    event = AuditEvent.objects.get(action="special_assessment.notice_sent")
    assert set(event.metadata) == {"assessment_id", "emailed", "paper"}
    created = AuditEvent.objects.get(action="mailing.created")
    assert set(created.metadata) <= {
        "kind",
        "audience",
        "letters",
        "homes",
        "consent_version",
    }
    text = str(created.metadata) + str(event.metadata)
    for owner in w["owners"]:
        with system_access("t"):
            person = Person.objects.get(user=owner)
        assert person.display_name not in text and owner.email not in text


def test_only_the_board_sends_and_owners_never_reach_the_mailing(client, w):  # noqa: F811
    sa = _levy(w, [DAY + datetime.timedelta(days=10)])
    with pytest.raises(Exception):  # noqa: B017 (PermissionDenied from policy.require)
        sa_service.send_notice(sa, actor=w["manager"])
    sa_service.send_notice(sa, actor=w["board"], on_worker=True)
    [mailing] = _mailings()
    client.force_login(w["owners"][1])
    response = client.get(reverse("paper_mail_detail", args=[mailing.pk]))
    assert response.status_code in (403, 404)


# --- 2. The owner's schedule ---------------------------------------------------------------


def test_installments_beyond_three_months_are_in_the_schedule(client, w):  # noqa: F811
    _dues()
    far = [datetime.date(2027, 5, 15), datetime.date(2027, 9, 15)]
    _levy(w, far)
    lot = w["lots"][0]
    rows = ledger.upcoming_charges(0, lot_id=lot.pk, installments=True)
    specials = [(r.due_on, r.amount_cents) for r in rows if r.kind == "special"]
    assert specials == [(far[0], 5_000), (far[1], 5_000)]
    # Three months of dues listed, as before; dues further ahead stay unlisted.
    assert [r.due_on for r in rows if r.kind == "dues"] == [
        datetime.date(2027, 1, 1),
        datetime.date(2027, 2, 1),
        datetime.date(2027, 3, 1),
    ]
    client.force_login(w["owners"][0])
    page = client.get(reverse("my_account")).content.decode()
    assert "Pond dredging \N{EN DASH} installment 1 of 2" in page
    assert "Pond dredging \N{EN DASH} installment 2 of 2" in page
    assert "May 15, 2027" in page and "Sep 15, 2027" in page


def test_credit_is_drawn_down_over_installments_in_date_order(client, w):  # noqa: F811
    _dues()
    lot = w["lots"][0]
    # $86.00 credit: covers the installment due before January's dues.
    ledger.record_payment(
        lot=lot, amount_cents=8_600, received_on=DAY, reference="check 1", actor=w["board"]
    )
    _levy(w, [datetime.date(2026, 12, 20), datetime.date(2027, 6, 20)])
    balance = ledger.balance(lot.pk)
    assert balance == -8_600
    rows = ledger.upcoming_charges(balance, lot_id=lot.pk, installments=True)
    seen = [(r.due_on, r.kind, r.amount_cents, r.covered_by_credit) for r in rows]
    assert seen[0] == (datetime.date(2026, 12, 20), "special", 5_000, True)
    assert seen[1] == (datetime.date(2027, 1, 1), "dues", DUES, False)  # $36.00 left
    assert seen[-1] == (datetime.date(2027, 6, 20), "special", 5_000, False)
    # A larger credit reaches the far installment only after the unlisted
    # months' dues (April and May) have used their share.
    enough = -(5_000 + DUES * 6 + 5_000)
    rows = ledger.upcoming_charges(enough, lot_id=lot.pk, installments=True)
    assert all(r.covered_by_credit for r in rows)
    short = enough + 1
    rows = ledger.upcoming_charges(short, lot_id=lot.pk, installments=True)
    assert not rows[-1].covered_by_credit and rows[-1].kind == "special"
    # The dashboard's next payment is the installment, covered by the credit.
    from core.dashboard_zones import next_payment

    nxt = next_payment(balance, lot.pk, DAY)
    assert nxt.due_on == datetime.date(2026, 12, 20) and nxt.amount_cents == 5_000
    assert nxt.covered_by_credit and "installment 1 of 2" in nxt.special
    client.force_login(w["owners"][0])
    page = client.get(reverse("my_account")).content.decode()
    assert "covered by credit" in page and "Pond dredging" in page


def test_dashboard_next_payment_adds_an_installment_due_with_the_dues(w):  # noqa: F811
    _dues()
    lot = w["lots"][0]
    _levy(w, [datetime.date(2027, 1, 1)])
    from core.dashboard_zones import next_payment

    nxt = next_payment(0, lot.pk, DAY)
    assert nxt.due_on == datetime.date(2027, 1, 1)
    assert nxt.amount_cents == DUES + 10_000 and not nxt.covered_by_credit
    assert nxt.autopay is None  # autopay is not on


def test_owner_b_never_sees_owner_a_schedule(client, w):  # noqa: F811
    _dues()
    # A custom table (rule off): only home A owes anything.
    community.set_rule(
        key=sa_service.EQUAL_RULE, value="false", citation="Declaration §8 (test)", actor=SYSTEM
    )
    sa_service.levy(
        title="Driveway apron",
        purpose="Home A's apron",
        total_cents=12_345,
        due_dates=[datetime.date(2027, 7, 1)],
        resolution_ref="Resolution 2026-21",
        custom={w["lots"][0].pk: 12_345},
        actor=w["board"],
    )
    client.force_login(w["owners"][0])
    assert "Driveway apron" in client.get(reverse("my_account")).content.decode()
    client.force_login(w["owners"][1])
    page = client.get(reverse("my_account")).content.decode()
    assert "Driveway apron" not in page and "$123.45" not in page
    assert ledger.upcoming_charges(0, lot_id=w["lots"][1].pk, installments=True)[-1].kind == (
        "dues"
    )


def test_showing_the_schedule_posts_nothing(client, w):  # noqa: F811
    _dues()
    _levy(w, [datetime.date(2027, 5, 15)])
    with system_access("t"):
        before = LedgerEntry.objects.count()
    events = set(AuditEvent.objects.values_list("pk", flat=True))
    client.force_login(w["owners"][0])
    client.get(reverse("my_account"))
    client.get(reverse("home"))
    with system_access("t"):
        assert LedgerEntry.objects.count() == before
    # Only the page visits' own records (e.g. the dashboard visit): nothing
    # about money, the assessment, mail or autopay.
    new = AuditEvent.objects.exclude(pk__in=events).values_list("action", flat=True)
    areas = {"ledger", "special_assessment", "mailing", "payments", "autopay", "budget"}
    assert not [a for a in new if a.split(".")[0] in areas]
