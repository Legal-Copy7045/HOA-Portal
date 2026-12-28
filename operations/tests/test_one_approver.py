"""One board member instead of two on small things (D-ONE-APPROVER): off until the board
turns each on, only within its limits, always with a fresh check, never one's own matter.
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from comms.models import BoardNotice
from core import approval_rules, security_level
from core.models import ApprovalRuleUse
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_approval_rules import stale
from documents import board_letters as bl
from documents.tests.test_board_letters import write
from ledger import chargebacks, payment_plans
from ledger.books.models import Fund
from ledger.chargebacks import ChargeBackError
from ledger.models import CollectionCase, PaymentPlanEvent
from ledger.tests import test_chargebacks, test_finance_gaps, test_journal_entries
from ledger.tests.test_chargebacks import _propose, fresh
from ledger.tests.test_finance_gaps import _arrears
from ledger.tests.test_journal_entries import NOV10, _enter, _lines
from operations import one_approver, standing
from operations.standing_models import StandingApproval, StandingHow
from operations.standing_specs import ONE_CHARGEBACK, ONE_JOURNAL, ONE_LETTER, PLANS
from operations.tests.standing_helpers import turn_on

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("high_security_level")]

homes = test_chargebacks.w
plans = test_finance_gaps.w
books = test_journal_entries.w
books_day = test_journal_entries._today
SMALL = {"each_cents": 100_00, "total_cents": 150_00}
TERMS = {"total_cents": 1000_00, "months": 6}


def allow(kind, w, limits=SMALL):
    return turn_on(kind, by=w.board, second=w.board2, limits=limits)


# --- Charge-backs ---------------------------------------------------------------------------


def test_a_small_charge_back_needs_one_board_member_once_it_is_on(
    homes, django_capture_on_commit_callbacks
):
    w = homes
    cb = _propose(w, cents=90_00, request=fresh(w.board))
    assert chargebacks.status(cb) == "waiting"  # off: two people, as before
    chargebacks.refuse(cb, note="again", actor=w.board)
    allow(ONE_CHARGEBACK, w)
    with django_capture_on_commit_callbacks(execute=True):
        cb = _propose(w, cents=95_00, request=fresh(w.board))
    assert cb.decision.alone and chargebacks.status(cb) == "approved"
    use = ApprovalRuleUse.objects.get(target_id=str(cb.pk))
    assert use.basis == approval_rules.BASIS_STANDING and use.by == w.board
    told = [m for m in mail.outbox if "Done by one person" in m.subject]
    assert told and "within the limit on Automations" in told[0].body


def test_a_charge_back_over_the_limit_or_the_homes_total_waits(homes):
    w = homes
    allow(ONE_CHARGEBACK, w)
    big = _propose(w, cents=100_01, request=fresh(w.board))
    assert chargebacks.status(big) == "waiting"
    with pytest.raises(ChargeBackError, match="different board member"):
        chargebacks.approve(big, actor=w.board, request=fresh(w.board))
    assert chargebacks.status(_propose(w, cents=90_00, request=fresh(w.board))) == "approved"
    over = _propose(w, cents=60_01, request=fresh(w.board))
    assert chargebacks.status(over) == "waiting"  # 150.01 for this home in thirty days
    other = _propose(w, cents=60_01, lot=w.lot_b, request=fresh(w.board))
    assert chargebacks.status(other) == "approved"  # counted for each home
    chargebacks.approve(over, actor=w.board2)
    assert not over.__class__.objects.unscoped("t").get(pk=over.pk).decision.alone


def test_without_the_check_it_waits_and_the_starter_may_finish_it_later(homes, client):
    w = homes
    allow(ONE_CHARGEBACK, w)
    cb = _propose(w, cents=50_00)
    assert chargebacks.status(cb) == "waiting"
    client.force_login(w.board)
    page = client.get(reverse("chargeback_detail", args=[cb.pk])).content.decode()
    assert 'value="approve"' in page
    chargebacks.approve(cb, actor=w.board, request=fresh(w.board))
    cb = cb.__class__.objects.unscoped("t").get(pk=cb.pk)
    assert cb.decision.alone
    page = client.get(reverse("chargeback_detail", args=[cb.pk])).content.decode()
    assert "by one board member" in page and "setup mode" not in page


def test_nobody_charges_their_own_home_and_the_manager_decides_nothing(homes):
    w = homes
    allow(ONE_CHARGEBACK, w)
    with pytest.raises(ChargeBackError, match="own home"):
        _propose(w, lot=w.board_home, cents=10_00, request=fresh(w.board))
    for who in (w.manager, w.owner_a):
        with pytest.raises(PermissionDenied):
            _propose(w, actor=who, cents=10_00, request=fresh(who))


def test_two_at_once_dont_go_over_the_total_together(homes, monkeypatch):
    w = homes
    allow(ONE_CHARGEBACK, w)
    waiting = _propose(w, cents=90_00)
    assert chargebacks.status(_propose(w, cents=80_00, request=fresh(w.board))) == "approved"
    # Judged small enough before the other one was saved:
    monkeypatch.setattr(approval_rules, "finish_alone", lambda *a, **k: "standing")
    with pytest.raises(ChargeBackError, match="second board member"):
        chargebacks.approve(waiting, actor=w.board, request=fresh(w.board))


def test_turned_off_it_needs_two_again_at_once(homes):
    w = homes
    row = allow(ONE_CHARGEBACK, w)
    standing.stop(row.pk, actor=w.board2)
    assert chargebacks.status(_propose(w, cents=10_00, request=fresh(w.board))) == "waiting"


def test_the_boards_notice_is_kept_with_what_one_person_finished(homes):
    """#741: a server that stops right after the commit loses neither."""
    w = homes
    allow(ONE_CHARGEBACK, w)
    with transaction.atomic():
        _propose(w, cents=10_00, request=fresh(w.board))
        assert BoardNotice.objects.filter(subject__startswith="Done by one person").count() == 1
        transaction.set_rollback(True)
    assert not BoardNotice.objects.filter(subject__startswith="Done by one person").exists()


def test_turned_off_while_it_was_being_finished_it_waits(homes, monkeypatch):
    w = homes
    row = allow(ONE_CHARGEBACK, w)
    waiting = _propose(w, cents=10_00)
    monkeypatch.setattr(approval_rules, "finish_alone", lambda *a, **k: "standing")
    monkeypatch.setattr(chargebacks, "small", lambda cb: True)
    standing.stop(row.pk, actor=w.board2)
    with pytest.raises(ChargeBackError, match="turned off"):
        chargebacks.approve(waiting, actor=w.board, request=fresh(w.board))


# --- Journal entries ------------------------------------------------------------------------


def test_a_small_operating_entry_needs_one_board_member(books_day, books):
    from ledger.books import adjustments

    w = books
    allow(ONE_JOURNAL, w)
    one = _enter(w.board, lines=_lines(100_00), typed=True, request=fresh(w.board))
    assert adjustments.status(one) == "approved" and one.decision.alone
    assert adjustments.status(
        _enter(w.board, lines=_lines(100_01), typed=True, request=fresh(w.board))
    ) == ("waiting")
    # 150.01 in thirty days, whoever enters it:
    more = _enter(w.board2, lines=_lines(50_01), typed=True, request=fresh(w.board2))
    assert adjustments.status(more) == "waiting"
    undone = adjustments.reverse(
        one, entry_on=NOV10, reason="wrong", actor=w.board, request=fresh(w.board)
    )
    assert adjustments.status(undone) == "waiting"  # its reversal counts too


def test_a_form_sent_twice_makes_one_entry(books_day, books):
    from ledger.books import adjustments

    allow(ONE_JOURNAL, books)

    def enter(reason):
        return adjustments.enter(
            entry_on=NOV10,
            reason=reason,
            lines=_lines(10_00),
            typed=True,
            actor=books.board,
            request=fresh(books.board),
        )

    first = enter("Bank fee")
    with pytest.raises(adjustments.JournalError, match=f"just saved this entry as {first.number}"):
        enter("Bank fee")
    assert adjustments.status(enter("Bank fee, second account")) == "approved"


@pytest.mark.parametrize("funds", [(Fund.RESERVE, Fund.RESERVE), (Fund.OPERATING, Fund.RESERVE)])
def test_an_entry_that_touches_the_reserve_needs_two(books_day, books, funds):
    from ledger.books import adjustments

    allow(ONE_JOURNAL, books)
    lines = _lines(10_00, dfund=funds[0], cfund=funds[1])
    entry = _enter(books.board, lines=lines, typed=True, request=fresh(books.board))
    assert adjustments.status(entry) == "waiting"


def test_the_managers_entry_still_waits_for_the_board(books_day, books):
    from ledger.books import adjustments

    allow(ONE_JOURNAL, books)
    entry = _enter(books.manager, lines=_lines(10_00), typed=True, request=fresh(books.manager))
    assert adjustments.status(entry) == "waiting"
    with pytest.raises(PermissionDenied):
        adjustments.approve(entry, actor=books.manager, request=fresh(books.manager))


# --- Board letters --------------------------------------------------------------------------


def test_the_writer_agrees_a_letter_once_it_is_on(homes, client):
    w = homes
    letter = write(w.board, [w.board])
    with pytest.raises(bl.LetterError, match="Another board member"):
        bl.agree(letter, actor=w.board, version_number=1, request=fresh(w.board))
    allow(ONE_LETTER, w, {})
    with pytest.raises(bl.LetterError):  # never without the check
        bl.agree(letter, actor=w.board, version_number=1)
    bl.agree(letter, actor=w.board, version_number=1, request=fresh(w.board))
    assert bl.state(letter).status == bl.AGREED
    client.force_login(w.board2)
    page = client.get(reverse("board_letter", args=[letter.pk])).content.decode()
    assert "Automations lets one board member agree" in page


def test_what_the_portal_started_spares_nobody_at_high(books_day, books):
    """Also before the hourly run turns it off."""
    from ledger.books import adjustments

    for kind, limits in ((ONE_JOURNAL, SMALL), (ONE_CHARGEBACK, SMALL), (ONE_LETTER, {})):
        row = StandingApproval.objects.create(kind=kind, limits=limits)
        standing.record_approval(row, None, None, how=StandingHow.START)
        assert standing.in_force(kind) is not None
    w = books
    entry = _enter(w.board, lines=_lines(50_00), typed=True, request=fresh(w.board))
    assert adjustments.status(entry) == "waiting"
    letter = write(w.board, [w.board])
    with pytest.raises(bl.LetterError, match="Another board member"):
        bl.agree(letter, actor=w.board, version_number=1, request=fresh(w.board))


def test_a_small_charge_back_waits_at_high_under_what_the_portal_started(homes):
    row = StandingApproval.objects.create(kind=ONE_CHARGEBACK, limits=SMALL)
    standing.record_approval(row, None, None, how=StandingHow.START)
    cb = _propose(homes, cents=50_00, request=fresh(homes.board))
    assert chargebacks.status(cb) == "waiting"


# --- Payment plans --------------------------------------------------------------------------


def monthly(cents, count, first=20):
    day = timezone.localdate() + datetime.timedelta(days=first)
    return payment_plans.even_installments(cents, count, day)


def prepare(w, case, items, **kw):
    return payment_plans.prepare(case, installments=items, actor=w["manager"], **kw)


@pytest.fixture
def case(plans):
    turn_on(PLANS, by=plans["board"], second=plans["board2"], limits=TERMS)
    return _arrears(plans)


def test_a_standard_plan_takes_effect_when_it_is_prepared(
    plans, case, client, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        plan = prepare(plans, case, monthly(300_00, 3))
    told = [m for m in mail.outbox if "standard payment plan" in m.subject]
    assert told and "$300.00 in 3 payments" in told[0].body
    client.force_login(plans["board"])
    page = client.get(reverse("payment_plans")).content.decode()
    assert "takes effect as soon as it is prepared" in page
    assert payment_plans.status(plan) == "active"
    with system_access("t"):
        event = PaymentPlanEvent.objects.get(plan=plan, kind="approved")
        case.refresh_from_db()
    assert event.by is None and "standard terms" in event.note
    assert case.state == "payment_plan"
    assert "payment plan of $300.00" in one_approver.recent_plans()[0][1]


def test_the_managers_plan_waits_under_what_the_portal_started(plans):
    """The manager decides nothing: theirs waits until the board approved the terms."""
    security_level.set_initial(security_level.MEDIUM)
    row = StandingApproval.objects.create(kind=PLANS, limits=TERMS)
    standing.record_approval(row, None, None, how=StandingHow.START)
    case = _arrears(plans)
    waits = prepare(plans, case, monthly(300_00, 3))
    assert payment_plans.status(waits) == "proposed"


@pytest.mark.parametrize("level, stands", [("medium", "active"), ("high", "proposed")])
def test_a_board_members_plan_under_the_starting_terms(plans, level, stands):
    security_level.set_initial(level)
    row = StandingApproval.objects.create(kind=PLANS, limits=TERMS)
    standing.record_approval(row, None, None, how=StandingHow.START)
    plan = payment_plans.prepare(
        _arrears(plans), installments=monthly(300_00, 3), actor=plans["board"]
    )
    assert payment_plans.status(plan) == stands
    if stands == "active":
        with system_access("t"):
            note = PaymentPlanEvent.objects.get(plan=plan, kind="approved").note
        assert "on from the start" in note and "board approved" not in note


@pytest.mark.parametrize("what", ["too_many", "starts_late", "gap", "weekly", "balloon", "note"])
def test_a_plan_outside_the_terms_waits_for_the_board(plans, case, what):
    first = timezone.localdate() + datetime.timedelta(days=20)
    items = {
        "too_many": monthly(300_00, 7),
        "starts_late": monthly(300_00, 3, first=40),
        "gap": [(first, 100_00), (first + datetime.timedelta(days=60), 200_00)],
        "weekly": [(first + datetime.timedelta(days=7 * n), 100_00) for n in range(3)],
        "balloon": [(first, 10_00), (first + datetime.timedelta(days=30), 290_00)],
        "note": monthly(300_00, 3),
    }[what]
    extra = {"note": "They asked for a pause in June"} if what == "note" else {}
    assert payment_plans.status(prepare(plans, case, items, **extra)) == "proposed"


def test_a_case_that_changed_while_the_plan_was_written_is_looked_at_again(
    plans, case, monkeypatch
):
    items = monthly(300_00, 3)
    real, seen = payment_plans.rule_with_citation, []

    def closed_meanwhile(key):
        if not seen:
            seen.append(key)
            CollectionCase.objects.unscoped("t").filter(pk=case.pk).update(state="closed")
        return real(key)

    monkeypatch.setattr(payment_plans, "rule_with_citation", closed_meanwhile)
    with pytest.raises(payment_plans.PaymentPlanError, match="changed meanwhile"):
        prepare(plans, case, items)


def test_after_the_board_canceled_a_plan_it_decides_the_next(plans, case):
    payment_plans.cancel(prepare(plans, case, monthly(300_00, 3)), note="no", actor=plans["board"])
    assert payment_plans.status(prepare(plans, case, monthly(300_00, 3))) == "proposed"


def test_after_a_missed_plan_the_board_decides(plans, case):
    plan = prepare(plans, case, monthly(300_00, 3))
    payment_plans._event(plan, "defaulted", actor=SYSTEM)
    payment_plans._return_case(plan, note="missed")
    assert payment_plans.status(prepare(plans, case, monthly(300_00, 3))) == "proposed"


def test_a_larger_debt_waits(plans):
    turn_on(
        PLANS,
        by=plans["board"],
        second=plans["board2"],
        limits={"total_cents": 299_99, "months": 6},
    )
    plan = prepare(plans, _arrears(plans), monthly(300_00, 3))
    assert payment_plans.status(plan) == "proposed"


# --- Turning it on --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind,limits",
    [
        (ONE_JOURNAL, {"each_cents": 200_00, "total_cents": 100_00}),
        (ONE_CHARGEBACK, {"each_cents": 200_00, "total_cents": 100_00}),
        (PLANS, {"total_cents": 100_00, "months": 25}),
    ],
)
def test_limits_that_make_no_sense_are_refused(homes, kind, limits):
    with pytest.raises(standing.StandingError):
        standing.propose(kind, limits=limits, actor=homes.board)


def test_turning_one_on_needs_a_second_member_and_a_fresh_check(homes):
    w = homes
    row = standing.propose(ONE_LETTER, actor=w.board, request=fresh(w.board))
    assert standing.in_force(ONE_LETTER) is None
    with pytest.raises(standing.StandingError):
        standing.approve(row.pk, actor=w.board2, request=stale(w.board2))
    standing.approve(row.pk, actor=w.board2, request=fresh(w.board2))
    assert standing.in_force(ONE_LETTER) is not None


def test_an_entry_another_page_prepared_waits_for_a_second_member(books):
    """The allowance and PostGrid's correction say that a second board member approves."""
    from ledger.books import adjustments

    allow(ONE_JOURNAL, books)
    fields = {
        "entry_on": NOV10,
        "reason": "Prepared by a page",
        "lines": _lines(50_00),
        "actor": books.board,
        "request": fresh(books.board),
    }
    assert adjustments.status(adjustments.enter(**fields)) == "waiting"
    fields["reason"] = "Typed on its own page"
    assert adjustments.status(adjustments.enter(**fields, typed=True)) == "approved"


@pytest.mark.parametrize("page", ["allowance", "postgrid"])
def test_nobody_finishes_alone_later_what_a_page_prepared(books_day, books, client, page):
    from comms.models import PostGridTrueUp
    from ledger.books import adjustments, allowance

    w = books
    allow(ONE_JOURNAL, w)
    reason = f"{allowance._reason_start(2026)} $50.00" if page == "allowance" else "PostGrid bill"
    entry = adjustments.enter(
        entry_on=NOV10, reason=reason, lines=_lines(50_00), actor=w.board, request=fresh(w.board)
    )
    if page == "postgrid":
        with system_access("t"):
            PostGridTrueUp.objects.create(
                month=NOV10.replace(day=1),
                bill_cents=1_00,
                estimated_cents=51_00,
                difference_cents=-50_00,
                journal_entry=entry,
                entered_by=w.board,
            )
    with pytest.raises(adjustments.JournalError, match="different board member"):
        adjustments.approve(entry, actor=w.board, request=fresh(w.board))
    client.force_login(w.board)
    shown = client.get(reverse("journal_entry", args=[entry.pk])).content.decode()
    assert 'value="approve"' not in shown
    adjustments.approve(entry, actor=w.board2, request=fresh(w.board2))
    assert adjustments.status(entry) == "approved"
    entry = type(entry).objects.get(pk=entry.pk)
    undo = adjustments.reverse(
        entry, entry_on=NOV10, reason="Wrong", actor=w.board, request=fresh(w.board)
    )
    assert adjustments.status(undo) == "waiting"  # two approved it, so two undo it
    with pytest.raises(adjustments.JournalError, match="different board member"):
        adjustments.approve(undo, actor=w.board, request=fresh(w.board))


def test_a_letter_to_oneself_or_ones_home_needs_another_member(homes):
    w = homes
    allow(ONE_LETTER, w, {})

    class Version:
        recipient_name = "Brightwater Paving"
        recipient_address = "9 Elsewhere Rd\nLakeview, PA 19000"
        owner_person_id = owner_lot_id = None

    v = Version()
    assert one_approver.letter(v, w.board)
    v.recipient_address = f"{w.board_home.street_address}\nLakeview, PA 19000"
    assert not one_approver.letter(v, w.board) and one_approver.letter(v, w.board2)
    # The owner's home chosen on the form counts too, whatever was typed (D-LETTER-WAYS).
    v.recipient_address = "9 Elsewhere Rd\nLakeview, PA 19000"
    v.owner_lot_id = w.board_home.pk
    assert not one_approver.letter(v, w.board) and one_approver.letter(v, w.board2)


@pytest.mark.parametrize(
    "to,name,same",
    [
        ("Mr. Casey Ng", "Casey A. Ng", True),
        ("Mrs. Casey Reed", "Casey Ann Reed", True),
        ("Casey and Morgan Reed", "Casey Reed", True),
        ("Morgan Reed", "Casey Reed", False),
        ("Joann Leeds", "Ann Lee", False),
        ("", "Casey Reed", False),
    ],
)
def test_names_written_a_little_differently(to, name, same):
    assert one_approver.same_name(to, name) is same


def test_a_letter_to_ones_own_written_differently_needs_another_member(homes, monkeypatch):
    from community.models import Lot, Person
    from core import conflicts
    from operations.models import Vendor

    w = homes
    allow(ONE_LETTER, w, {})

    class Version:
        recipient_name = "Someone Else"
        recipient_address = "12 Hillcrest Ln., Lakeview, PA 19000"
        owner_person_id = owner_lot_id = None

    v = Version()
    assert one_approver.letter(v, w.board)
    Lot.objects.unscoped("t").filter(pk=w.board_home.pk).update(street_address="12 Hillcrest Lane")
    assert not one_approver.letter(v, w.board)
    v.recipient_address = "112 Hillcrest Ln., Lakeview, PA 19000"  # another home there
    assert one_approver.letter(v, w.board)
    v.recipient_address = "PO Box 9, Lakeview, PA 19000"
    assert one_approver.letter(v, w.board)
    Person.objects.unscoped("t").filter(user=w.owner_a).update(display_name="Casey A. Reed")
    v.recipient_name = "Ms. Casey Reed"
    assert one_approver.letter(v, w.board)
    monkeypatch.setattr(conflicts, "shares_a_home", lambda a, p, **k: p.user_id == w.owner_a.pk)
    assert not one_approver.letter(v, w.board)
    mine = Vendor.objects.create(name="Tanglefoot Paving, LLC")
    v.recipient_name = "Tanglefoot Paving"
    assert one_approver.letter(v, w.board)
    monkeypatch.setattr(conflicts, "is_own", lambda a, obj, **k: obj == mine)
    assert not one_approver.letter(v, w.board)
