"""The paper statements go in the mail by themselves (D-STATEMENT-AUTO): off until the
board turns it on and one batch went by hand, never over the limit, and anything out
of the ordinary stops or is held back. A fake PostGrid; fictional data only."""

from __future__ import annotations

import datetime
import secrets

import pytest
from django.core import mail
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import paper_statements, papermail, print_mail, service_send, statement_autosend
from comms.models import HeldStatement, HeldStatementMark, Mailing, ServiceSend, StatementRun
from comms.tests.test_print_mail import LIVE_KEY, w  # noqa: F401  (fixture)
from comms.tests.worker import run_sends
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger import statement_checks
from ledger.models import EntryKind, LedgerEntry
from operations import standing
from operations.models import Invoice
from operations.standing_specs import STATEMENTS
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
LIMITS = {"batch_cents": 500_00, "rise_cents": 100_00}


def charge(lot, cents=2500, on=None):
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description="Gate fob",
        posted_on=on or TODAY - datetime.timedelta(days=70),
        actor=SYSTEM,
    )


@pytest.fixture
def s(w, monkeypatch):  # noqa: F811
    """Six homes that owe a little; a site where nothing real is mailed."""
    from community import services as community
    from core import environment

    monkeypatch.setattr(environment, "is_production", lambda: False)
    # As if earlier batches were about as large (``test_many_more_letters...``).
    monkeypatch.setattr(statement_autosend, "MORE_LETTERS", 10)

    w["lots"] = [w["lot_a"], w["lot_b"]]
    for n in range(3, 7):
        lot = LotFactory(street_address=f"{n} Gamma Way\nAnytown, PA 19380")
        community.record_ownership(
            person=PersonFactory(), lot=lot, start_date=days_ago(300), actor=SYSTEM
        )
        w["lots"].append(lot)
    for lot in w["lots"]:
        charge(lot)
    return w


def on(s, **limits):
    return turn_on(
        STATEMENTS,
        by=s["board"],
        second=s["board2"],
        limits=LIMITS | limits,
        category=s["postage"],
        days=70,
    )


def batch():
    return Mailing.objects.unscoped("test").filter(kind="statement").get()


def monthly_run():
    """What the monthly statement run does for the homes on paper."""
    from comms import services

    services.mail_paper_statements(year=TODAY.year, month=TODAY.month)
    return batch()


def go():
    monthly_run()
    return statement_autosend.run()


def live(s, settings):
    settings.POSTGRID_API_KEY = LIVE_KEY
    s["fake"].live = True


def runs():
    return StatementRun.objects.unscoped("test")


def sends():
    return ServiceSend.objects.unscoped("test")


def the_run():
    return runs().get()


def letters(s):
    return len(s["fake"].letters())


# --- Off, and when it may be turned on ----------------------------------------------------


def test_off_until_the_board_turns_it_on(s):
    assert statement_autosend.run() == "off"
    assert not Mailing.objects.unscoped("test").exists() and not letters(s)


def test_one_batch_by_hand_comes_first(s):
    with pytest.raises(standing.StandingError, match="Send one batch"):
        standing.propose(STATEMENTS, limits=LIMITS, category_id=s["postage"].pk, actor=s["board"])
    mailing = paper_statements.prepare(actor=s["board"])
    print_mail.send(mailing, actor=s["board"], category=s["postage"])
    row = standing.propose(STATEMENTS, limits=LIMITS, category_id=s["postage"].pk, actor=s["board"])
    assert standing.in_force(STATEMENTS) is None  # a second board member decides
    with pytest.raises(standing.StandingError):
        standing.approve(row.pk, actor=s["board"])
    standing.approve(row.pk, actor=s["board2"])
    assert standing.in_force(STATEMENTS).approval == row


def test_in_production_a_test_key_does_not_count(s, monkeypatch):
    from core import environment

    on(s)
    monthly_run()
    monkeypatch.setattr(environment, "is_production", lambda: True)
    assert "test key" in statement_autosend.not_ready()
    assert statement_autosend.run() == StatementRun.STOPPED and not letters(s)


def test_a_test_key_put_in_before_the_letters_go_stops_the_send(s, monkeypatch):
    from core import environment

    on(s)
    assert go() == StatementRun.QUEUED
    monkeypatch.setattr(environment, "is_production", lambda: True)
    run_sends(batch())
    assert not letters(s) and statement_autosend.trouble() is not None


def test_a_batch_from_before_it_was_turned_on_is_left_to_people(s):
    monthly_run()
    turn_on(
        STATEMENTS, by=s["board"], second=s["board2"], limits=LIMITS, category=s["postage"], days=0
    )
    assert statement_autosend.run() == "nothing" and not letters(s)
    assert [i for i in items_for(s["board"]) if "Mail the paper letters" in i.title]


# --- The batch goes -----------------------------------------------------------------------


def test_the_batch_goes_once_under_the_boards_approval(s, settings):
    live(s, settings)
    approval = on(s)
    assert statement_autosend.run() == "nothing"  # no batch before the monthly run
    monthly_run()
    assert not [i for i in items_for(s["board"]) if "paper letters" in i.title]  # not asked
    assert statement_autosend.run() == StatementRun.QUEUED
    send = sends().get()
    assert send.requested_by is None and send.standing == approval
    run_sends(batch())
    assert letters(s) == 6
    invoice = Invoice.objects.get()
    assert invoice.entered_by == s["board"]
    row = the_run()
    assert (row.letters, row.held) == (6, 0) and row.estimated_cents == invoice.amount_cents
    assert statement_autosend.run() == "nothing" and letters(s) == 6
    event = AuditEvent.objects.get(action="mailing.statements_auto")
    assert event.metadata["standing_id"] == approval.pk
    assert not [i for i in items_for(s["board"]) if "statements for" in i.title.lower()]


def test_owners_who_chose_email_get_no_paper(s):
    from community.models import ContactProfile, Person

    with system_access("test"):
        person = Person.objects.get(user=s["owner_a"])
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={"electronic_notice_consent": True, "consent_changed_at": timezone.now()},
        )
    on(s)
    go()
    lots = {x["lot"].pk for x in papermail.letters(batch())}
    assert s["lot_a"].pk not in lots and len(lots) == 5


def test_a_batch_a_person_prepared_is_left_alone(s):
    on(s)
    paper_statements.prepare(actor=s["board"])
    assert statement_autosend.run() == "nothing" and not sends().exists()


def test_a_batch_people_were_asked_to_mail_is_left_to_them(s, monkeypatch):
    """Two days on, somebody may have printed it: never a second copy."""
    on(s)
    monthly_run()
    monkeypatch.setattr(statement_autosend, "WITHIN", datetime.timedelta(0))
    assert [i for i in items_for(s["board"]) if "paper letters" in i.title]
    assert statement_autosend.run() == "nothing" and not letters(s)


# --- The whole batch stops ----------------------------------------------------------------


def stopped(s, words):
    with TestCase.captureOnCommitCallbacks(execute=True):
        assert go() == StatementRun.STOPPED
    row = the_run()
    assert words in row.reason and not sends().exists()
    assert not letters(s)
    mine = [i for i in items_for(s["board"]) if "did not mail the statements" in i.title]
    assert not [i for i in items_for(s["board"]) if "paper letters" in i.title]  # once
    assert len(mine) == 1 and words[:12].lower() in mine[0].detail.lower()
    assert [m for m in mail.outbox if "were not mailed" in m.subject]
    assert statement_autosend.run() == "nothing"  # not tried again and again


def test_a_batch_over_the_limit_is_not_sent(s):
    on(s, batch_cents=100)
    stopped(s, "over the $1.00 limit")


def test_many_more_letters_than_last_time_stops_it(s, monkeypatch):
    on(s)
    monkeypatch.setattr(statement_autosend, "MORE_LETTERS", 2)
    stopped(s, "6 letters, and the last batch had 0")


def test_most_homes_out_of_the_ordinary_stops_it(s):
    on(s)
    for lot in s["lots"][:4]:
        charge(lot, 900_00, on=TODAY)
    stopped(s, "4 of 6 statements are out of the ordinary")


def test_the_mail_hold_stops_it(s, monkeypatch, settings):
    from comms import mailhold

    live(s, settings)
    on(s)
    monthly_run()
    monkeypatch.setattr(mailhold, "active", lambda: True)
    assert statement_autosend.run() == StatementRun.STOPPED
    assert "on hold" in the_run().reason and not letters(s)


def test_the_service_switched_off_stops_it(s):
    from core import features

    on(s)
    features.set_feature("print_mail_service", False, actor=SYSTEM)
    stopped(s, "switched off")


def test_a_person_sends_it_after_a_stop(s):
    on(s, batch_cents=100)
    go()
    assert statement_autosend.trouble() is not None
    service_send.queue(batch(), actor=s["board"], category=s["postage"])
    assert statement_autosend.trouble() is None


def test_turned_off_before_the_letters_go_nothing_is_mailed(s):
    approval = on(s)
    go()
    standing.stop(approval.pk, actor=s["board2"])
    run_sends(batch())
    assert not letters(s) and not Invoice.objects.exists()
    assert "stopped" in statement_autosend.trouble()["why"]
    assert [i for i in items_for(s["board"]) if "did not mail the statements" in i.title]


def test_turned_off_while_the_letters_are_checked_nothing_is_mailed(s, monkeypatch):
    approval, real = on(s), statement_autosend.unusual

    def stopped_meanwhile(mailing, rise):
        standing.stop(approval.pk, actor=s["board2"])
        return real(mailing, rise)

    go()
    monkeypatch.setattr(statement_autosend, "unusual", stopped_meanwhile)
    run_sends(batch())
    assert not letters(s) and not Invoice.objects.exists()
    assert statement_autosend.trouble() is not None


def test_a_lowered_limit_while_the_letters_are_checked_stops_them(s, monkeypatch):
    approval, real = on(s), statement_autosend.unusual

    def lowered_meanwhile(mailing, rise):
        values = {"rise_cents": rise - 1}
        standing.set_tolerances(approval.pk, values, actor=s["board2"])
        return real(mailing, rise)

    go()
    monkeypatch.setattr(statement_autosend, "unusual", lowered_meanwhile)
    run_sends(batch())
    assert not letters(s) and not Invoice.objects.exists()


def test_the_cost_is_checked_again_as_the_letters_go(s, monkeypatch):
    on(s)
    go()
    monkeypatch.setattr(print_mail, "_tenths", lambda *a, **k: 200_000)
    run_sends(batch())
    assert print_mail.provider_mailing(batch()) is None and not Invoice.objects.exists()
    canceled = [c for c in s["fake"].calls if c["method"] == "DELETE"]
    assert len(canceled) == letters(s) == 2  # the third would have passed $500.00
    assert statement_autosend.trouble() is not None


# --- One home's statement is held back ----------------------------------------------------


def held(s, lot, why):
    assert go() == StatementRun.QUEUED
    run_sends(batch())
    assert letters(s) == 5 and the_run().held == 1
    row = HeldStatement.objects.unscoped("test").get()
    assert row.lot == lot and why in row.reason
    return row


def test_a_balance_that_jumped_is_held_back(s):
    on(s)
    charge(s["lot_a"], 100_00, on=TODAY)  # as much as allowed
    charge(s["lot_b"], 100_01, on=TODAY)
    held(s, s["lot_b"], "went up much more than usual")


def test_a_charge_dated_later_is_no_surprise_yet(s):
    """The statement doesn't show it either."""
    on(s)
    charge(s["lot_b"], 500_00, on=TODAY + datetime.timedelta(days=5))
    assert go() == StatementRun.QUEUED
    run_sends(batch())
    assert the_run().held == 0


def test_a_deposit_that_names_many_homes_holds_them_all(monkeypatch):
    from types import SimpleNamespace

    from ledger.bankfeeds import matching, owner_hints

    line = SimpleNamespace(pk=1, amount_cents=5000, posted_on=TODAY, description="ZELLE EXAMPLE")
    homes = [
        {
            "account": SimpleNamespace(
                pk=n, lot_id=n, number=str(n), lot=SimpleNamespace(label=f"Lot {n}")
            ),
            "names": {"EXAMPLE"},
            "street": ["1", "MADEUP"],
        }
        for n in range(1, 6)
    ]
    monkeypatch.setattr(matching, "unmatched_lines", lambda limit: [line])
    monkeypatch.setattr(owner_hints, "_accounts_on", lambda day: homes)
    monkeypatch.setattr(statement_checks, "_on_the_account", lambda line, account: False)
    assert statement_checks._deposits(TODAY, TODAY) == {1, 2, 3, 4, 5}
    assert len(owner_hints.hints_for(line)) == 3  # a page still shows a few


def test_an_account_with_the_attorney_is_held_back(s, monkeypatch):
    on(s)
    monkeypatch.setattr(
        statement_checks,
        "_with_attorney",
        lambda lots: {(s["lot_a"].pk, None)} & {(x, None) for x in lots},
    )
    held(s, s["lot_a"], "attorney")


def test_a_deposit_not_on_the_account_yet_holds_the_statement(s, monkeypatch):
    on(s)
    letter_accounts = []
    real = paper_statements.letter_account

    def seen(mailing, letter):
        account = real(mailing, letter)
        letter_accounts.append((letter["lot"].pk, account))
        return account

    monkeypatch.setattr(paper_statements, "letter_account", seen)
    monkeypatch.setattr(
        statement_checks,
        "_deposits",
        lambda today, since: {a for lot, a in letter_accounts if lot == s["lot_a"].pk},
    )
    held(s, s["lot_a"], "bank deposit")


def test_an_address_that_cant_be_read_is_held_back(s):
    from community import services as community

    on(s)
    lot = LotFactory(street_address="100 Makebelieve Creek Drive")
    community.record_ownership(
        person=PersonFactory(), lot=lot, start_date=days_ago(300), actor=SYSTEM
    )
    charge(lot)
    assert go() == StatementRun.QUEUED
    run_sends(batch())
    row = HeldStatement.objects.unscoped("test").get()
    assert row.lot == lot and "address" in row.reason and letters(s) == 6


def test_a_held_statement_can_be_closed_as_not_needed(s, settings, client):
    live(s, settings)
    on(s)
    charge(s["lot_b"], 200_00, on=TODAY)
    row = held(s, s["lot_b"], "went up")
    assert [i for i in items_for(s["board"]) if "was held back" in i.title]
    client.force_login(s["owner_a"])
    url = reverse("paper_mail_held_mailed", args=[batch().pk])
    data = {"held": row.pk, "not_needed": "1"}
    assert client.post(url, data).status_code in (403, 404)
    client.force_login(s["board"])
    client.post(url, data)
    assert HeldStatementMark.objects.unscoped("test").get().not_needed
    assert not [i for i in items_for(s["board"]) if "was held back" in i.title]
    assert AuditEvent.objects.filter(action="mailing.held_statement_closed").exists()


# --- Records and pages --------------------------------------------------------------------


def test_a_send_is_authorized_by_a_person_or_the_approval_never_neither(s):
    approval = on(s)
    mailing = paper_statements.prepare(actor=s["board"])
    fields = {"mailing": mailing, "provider": "postgrid", "category": s["postage"]}
    for by, row in ((None, None), (s["board"], approval)):
        with pytest.raises(IntegrityError), transaction.atomic():
            ServiceSend.objects.create(
                token=secrets.token_hex(4), requested_by=by, standing=row, **fields
            )
    with pytest.raises(ValueError, match="authorized"):
        service_send.queue(mailing, actor=SYSTEM, category=s["postage"])


def test_the_record_is_append_only(s):
    on(s)
    go()
    with pytest.raises(AppendOnlyError):
        the_run().delete()


def test_paper_mail_says_the_portal_does_it(s, client):
    client.force_login(s["board"])
    assert b"auto-statements-on" not in client.get(reverse("paper_mail")).content
    on(s, batch_cents=100)
    assert b"auto-statements-on" in client.get(reverse("paper_mail")).content
    go()
    page = client.get(reverse("paper_mail")).content.decode()
    assert 'data-testid="auto-statements-trouble"' in page and "over the $1.00 limit" in page
    assert "not sent" in statement_autosend.recent()[0][1]


def test_a_board_member_with_an_interest_in_postgrid_takes_no_step(s, monkeypatch):
    from operations import service_topups

    def refuse(actor, service, action, request):
        raise service_topups.TopUpError("You have a disclosed interest.")

    monkeypatch.setattr(service_topups, "_refuse_own", refuse)
    monkeypatch.setattr(statement_autosend, "not_ready", lambda: "")
    with pytest.raises(standing.StandingError, match="interest"):
        standing.propose(STATEMENTS, limits=LIMITS, category_id=s["postage"].pk, actor=s["board"])


def test_the_job_is_paused_on_the_test_site(s, monkeypatch):
    from comms import tasks
    from core import environment

    on(s)
    monkeypatch.setattr(environment, "is_test", lambda: True)
    assert tasks.mail_statements(0) == 0 and not runs().exists()


def test_a_jump_counts_the_assessments_since_the_last_statement(s, monkeypatch):
    """Two months' assessments and the allowance are usual; a cent more is not."""
    from ledger import services

    monkeypatch.setattr(services, "monthly_assessment_cents", lambda month: 50_00)
    lot = s["lot_a"]
    since = TODAY - datetime.timedelta(days=30)
    charge(lot, 200_00, on=TODAY)
    row = [(0, lot.pk, None)]
    months = [TODAY, TODAY]
    assert not statement_checks.concerns(
        row, since=since, months=months, rise_cents=100_00, seen_at=None
    )
    charge(lot, 1, on=TODAY)
    assert statement_checks.concerns(
        row, since=since, months=months, rise_cents=100_00, seen_at=None
    )


def test_owners_never_see_it(s):
    owner = make_member(lots=[LotFactory()])
    on(s, batch_cents=100)
    go()
    assert not [i for i in items_for(owner) if i.area == "Paper mail"]


# --- After the first review ---------------------------------------------------------------


def rose(lot, seen_at, allowed=100_00):
    since = TODAY - datetime.timedelta(days=30)
    return statement_checks._rose(lot.pk, None, since, seen_at, allowed)


def test_a_charge_dated_back_counts_as_new(s):
    seen = timezone.now()
    charge(s["lot_a"], 300_00)  # dated 70 days ago, recorded after the last statement
    assert rose(s["lot_a"], seen) and not rose(s["lot_b"], seen)


def test_a_special_assessment_installment_is_no_surprise(s):
    with system_access("test"):
        LedgerEntry.objects.create(
            lot=s["lot_a"],
            account_id=LedgerEntry.objects.filter(lot=s["lot_a"]).first().account_id,
            posted_on=TODAY,
            kind=EntryKind.SPECIAL_ASSESSMENT,
            amount_cents=300_00,
            description="Basin repair",
        )
    assert not rose(s["lot_a"], None)
    charge(s["lot_a"], 101_00, on=TODAY)
    assert rose(s["lot_a"], None)


def test_a_payment_already_on_the_account_holds_nothing(s, monkeypatch):
    from types import SimpleNamespace

    from ledger.bankfeeds import matching, owner_hints

    entry = ledger.record_payment(
        lot=s["lot_a"],
        amount_cents=25_00,
        received_on=TODAY,
        method="bank",
        actor=s["board"],
    )
    line = SimpleNamespace(pk=1, amount_cents=25_00, posted_on=TODAY)
    hint = SimpleNamespace(account_id=entry.account_id)
    monkeypatch.setattr(matching, "unmatched_lines", lambda limit: [line])
    monkeypatch.setattr(
        owner_hints, "suggestions", lambda lines, most: [{"line": line, "hint": hint}]
    )
    assert statement_checks._deposits(TODAY, TODAY) == set()
    line.amount_cents = 26_00  # another amount: not recorded yet
    assert statement_checks._deposits(TODAY, TODAY) == {entry.account_id}


def test_a_board_member_never_closes_their_own_homes_statement(s, settings):
    from core.conflicts import AUDIT_ACTION

    live(s, settings)
    on(s)
    charge(s["lot_b"], 200_00, on=TODAY)
    row = held(s, s["lot_b"], "went up")
    mine = make_member(board=True, lots=[s["lot_b"]])
    with pytest.raises(print_mail.PrintMailError):
        print_mail.mark_held_mailed(row, actor=mine, not_needed=True)
    assert not HeldStatementMark.objects.unscoped("test").exists()
    assert AuditEvent.objects.filter(action=AUDIT_ACTION, actor=mine).exists()


def test_a_lowered_limit_does_not_drop_the_month(s, monkeypatch):
    on(s)
    monthly_run()
    monkeypatch.setattr(statement_autosend, "not_ready", lambda: "")
    standing.propose(
        STATEMENTS,
        limits=LIMITS | {"batch_cents": 400_00},
        category_id=s["postage"].pk,
        actor=s["board"],
    )
    assert standing.in_force(STATEMENTS).limits["batch_cents"] == 400_00
    assert statement_autosend.run() == StatementRun.QUEUED


def test_turned_off_and_on_again_starts_anew(s):
    first = on(s)
    monthly_run()
    standing.stop(first.pk, actor=s["board"])
    turn_on(
        STATEMENTS, by=s["board"], second=s["board2"], limits=LIMITS, category=s["postage"], days=0
    )
    assert statement_autosend.run() == "nothing" and not letters(s)


def test_opening_statements_are_not_the_last_batch(s, monkeypatch):
    print_mail.send(
        paper_statements.prepare(actor=s["board"]), actor=s["board"], category=s["postage"]
    )
    assert len(statement_autosend._batches()) == 1
    monkeypatch.setattr(paper_statements, "OPENING", batch().statement_period)
    assert statement_autosend._batches() == []


def test_a_batch_a_person_closed_meanwhile_is_no_failure(s, monkeypatch):
    on(s)
    monthly_run()

    def closed(mailing, limits):
        papermail.record_mailed(mailing, mailed_on=TODAY, actor=s["board"])
        raise print_mail.PrintMailError("already marked as mailed")

    monkeypatch.setattr(statement_autosend, "_checked", closed)
    monkeypatch.setattr(statement_autosend.transaction, "atomic", _no_transaction)
    mail.outbox.clear()
    assert statement_autosend.run() == "nothing"
    assert not runs().exists() and not mail.outbox


def _no_transaction():
    """The other person's step is its own transaction, so the job's never undoes it."""
    from contextlib import nullcontext

    return nullcontext()


def test_the_automations_page_says_what_really_went(s):
    on(s)
    charge(s["lot_b"], 200_00, on=TODAY)
    go()
    assert "being sent" in statement_autosend.recent()[0][1]
    run_sends(batch())
    words = statement_autosend.recent()[0][1]
    assert "5 sent" in words and "1 held back" in words


def test_paper_mail_does_not_ask_to_print_what_the_portal_mails(s, client):
    on(s)
    monthly_run()
    client.force_login(s["board"])
    page = client.get(reverse("paper_mail")).content.decode()
    assert "auto-statements-taking" in page and "print them and mark them mailed" not in page


def test_a_stop_says_when_postgrid_may_still_mail_some(s, monkeypatch):
    """Printing the batch then would reach those homes twice."""
    on(s)
    assert go() == StatementRun.QUEUED
    row = the_run()
    assert "dashboard" not in statement_autosend._send_stopped(row)
    monkeypatch.setattr(service_send, "to_check", lambda mailing: {"lost": [3], "left": []})
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        statement_autosend.failed(row.send)
    body = " ".join(mail.outbox[-1].body.split())
    assert "PostGrid may still mail some of the letters" in body and "dashboard" in body


@pytest.mark.parametrize(("since", "found"), [(80, True), (10, False)], ids=["quarter", "month"])
def test_a_deposit_since_the_last_statement_counts_however_long_ago(monkeypatch, since, found):
    """Quarterly statements look back over the quarter."""
    from types import SimpleNamespace

    from ledger.bankfeeds import matching, owner_hints

    line = SimpleNamespace(pk=1, amount_cents=5000, posted_on=TODAY - datetime.timedelta(days=70))
    monkeypatch.setattr(matching, "unmatched_lines", lambda limit: [line])
    hint = SimpleNamespace(account_id=7)
    monkeypatch.setattr(
        owner_hints, "suggestions", lambda lines, most: [{"line": x, "hint": hint} for x in lines]
    )
    monkeypatch.setattr(statement_checks, "_on_the_account", lambda line, account: False)
    accounts = statement_checks._deposits(TODAY, TODAY - datetime.timedelta(days=since))
    assert accounts == ({7} if found else set())


def test_an_account_brought_over_with_the_attorney_is_held_back(s, monkeypatch):
    """Recorded at the start of the books, with no collection case here (D169)."""
    from ledger import carried_stage

    on(s)
    monkeypatch.setattr(carried_stage, "with_attorney", lambda lot_id: lot_id == s["lot_a"].pk)
    held(s, s["lot_a"], "attorney")


def test_the_invoice_names_who_set_it_up_not_who_lowered_a_limit(s, settings, monkeypatch):
    """Else the member who set it up could approve the invoice."""
    live(s, settings)
    on(s)
    monkeypatch.setattr(statement_autosend, "not_ready", lambda: "")
    lower = LIMITS | {"batch_cents": 400_00}
    standing.propose(STATEMENTS, limits=lower, category_id=s["postage"].pk, actor=s["board2"])
    assert go() == StatementRun.QUEUED
    run_sends(batch())
    assert Invoice.objects.get().entered_by == s["board"]


def test_a_settled_special_assessment_does_not_hide_another_charge(s):
    with system_access("test"):
        entry = LedgerEntry.objects.filter(lot=s["lot_a"]).first()
        for kind, cents in (
            (EntryKind.SPECIAL_ASSESSMENT, 1000_00),
            (EntryKind.PAYMENT, -1000_00),
        ):
            LedgerEntry.objects.create(
                lot=s["lot_a"],
                account_id=entry.account_id,
                posted_on=TODAY,
                kind=kind,
                amount_cents=cents,
                description="Basin repair",
            )
    assert not rose(s["lot_a"], None)
    charge(s["lot_a"], 900_00, on=TODAY)
    assert rose(s["lot_a"], None)


def test_a_charge_reversed_again_is_no_surprise(s):
    with system_access("test"):
        entry = LedgerEntry.objects.filter(lot=s["lot_a"]).first()
        common = {"lot": s["lot_a"], "account_id": entry.account_id, "posted_on": TODAY}
        rows = LedgerEntry.objects
        rows.create(
            **common, kind=EntryKind.SPECIAL_ASSESSMENT, amount_cents=1000_00, description="Basin"
        )
        wrong = rows.create(
            **common, kind=EntryKind.OTHER_CHARGE, amount_cents=900_00, description="Mistake"
        )
        assert rose(s["lot_a"], None)
        rows.create(
            **common,
            kind=EntryKind.REVERSAL,
            amount_cents=-900_00,
            description="Taken back",
            reverses=wrong,
        )
    assert not rose(s["lot_a"], None)


def _name_in_the_disclosure(monkeypatch, user):
    from operations import service_topups, vendor_onboarding
    from operations.models import Vendor

    vendor = Vendor.objects.create(name="PostGrid interest (demo)")
    monkeypatch.setattr(service_topups, "vendors", lambda service: [vendor])
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda u, pk: u == user and pk == vendor.pk
    )


def test_an_interest_in_postgrid_recorded_later_stops_it(s, monkeypatch):
    on(s)
    monthly_run()
    _name_in_the_disclosure(monkeypatch, s["board2"])
    assert statement_autosend.run() == StatementRun.STOPPED
    assert "conflict of interest" in the_run().reason and letters(s) == 0


def test_an_interest_recorded_before_the_letters_go_stops_them(s, monkeypatch):
    on(s)
    assert go() == StatementRun.QUEUED
    _name_in_the_disclosure(monkeypatch, s["board"])
    run_sends(batch())
    assert letters(s) == 0
    assert "stopped" in statement_autosend.recent()[0][1]


def test_paper_mail_does_not_ask_to_print_what_is_on_its_way(s, client, settings):
    live(s, settings)
    on(s)
    assert go() == StatementRun.QUEUED
    client.force_login(s["board"])
    for _ in range(2):  # being sent, then sent
        page = client.get(reverse("paper_mail")).content.decode()
        assert "auto-statements-gone" in page and "print them and mark" not in page
        run_sends(batch())


def test_a_home_on_hold_is_held_back(s):
    """A bankruptcy: a person decides whether to write (D-COLLECT-AUTO)."""
    from ledger import collection_holds

    on(s)
    collection_holds.place(s["lot_a"], reason="bankruptcy", actor=s["board2"])
    held(s, s["lot_a"], "on hold")
