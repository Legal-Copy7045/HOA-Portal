"""Catch-up 0.218.0: what a home sale leaves behind, the owners' import, dues charged again."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import sendable
from community import register_import as ri
from community import services as community
from community.models import Account, AccountChangeRequest, CommunityProfile, Lot, Ownership, today
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from community.tests.test_register_shared_email import _check_as, _importer
from compliance import services
from compliance.models import Violation, ViolationState
from compliance.tests.test_home_sold import EXEMPT, _fresh, _sell
from compliance.tests.test_home_sold import w as sale  # noqa: F401
from core import search
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import accounts, yearly_summary
from ledger import services as ledger
from ledger.books import periods
from ledger.tests.test_catch_up_part46 import _reversed
from ledger.tests.test_catch_up_part46 import w as dues_w  # noqa: F401

pytestmark = pytest.mark.django_db
# ruff: noqa: F811 (other files' own fixtures are imported)


# --- The seller's own notice, after the sale -----------------------------------------------


def _letter(client, v, part=""):
    url = reverse("violation_letter", args=[v.pk])
    return client.get(url + (f"?letter={part}" if part else ""))


def test_the_sellers_letter_keeps_the_date_they_were_given(client, sale):
    """#746 point 1: it lost its date to fix it by, also once the buyer had their own."""
    theirs = sale["v"].cure_by
    community.set_rule(key="violation.cure_days", value="40", citation="t", actor=sale["board"])
    _sell(sale)
    client.force_login(sale["seller"])
    words = f"{theirs:%B} {theirs.day}, {theirs.year}"
    assert words in pdf_text(_letter(client, sale["v"]).content)
    v = services.VIOLATION.apply(_fresh(sale["v"]), "send_notice", actor=sale["board"])
    assert v.cure_by != theirs
    text = pdf_text(_letter(client, v).content)
    assert words in text and f"{v.cure_by:%B} {v.cure_by.day}, {v.cure_by.year}" not in text


def test_the_board_sends_no_letter_of_a_notice_set_aside_at_a_sale(sale):
    """#746 point 1."""
    key = str(sale["v"].pk)
    assert sendable.violation_notice(key, sale["board"]) is not None
    _sell(sale)
    assert sendable.violation_notice(key, sale["board"]) is None
    services.VIOLATION.apply(_fresh(sale["v"]), "send_notice", actor=sale["board"])
    assert sendable.violation_notice(key, sale["board"]) is not None


def test_the_seller_still_opens_the_letters_of_their_own_time(sale):
    """#765 points 8 and 9: the hearing's letter, and the decision's once it was cured."""
    v, board = sale["v"], sale["board"]
    v = services.VIOLATION.apply(v, "schedule_hearing", actor=board, note="January 5, 7 PM (test)")
    before = services.letter_moment(v, "hearing")
    _sell(sale)
    v = services.VIOLATION.apply(_fresh(v), "send_notice", actor=board)
    assert before is not None
    assert services.letter_moment(v, "hearing", reader=sale["seller"]) == before
    assert services.letter_moment(v, "hearing", reader=sale["buyer"]) is None


def test_a_notice_sent_between_the_deed_and_its_recording_stays_the_sellers(client, sale):
    """#746 point 3."""
    community.transfer_lot(
        sale["lot"],
        new_owners=[sale["buyer"].person],
        transfer_date=days_ago(5),
        actor=sale["board"],
        contribution=EXEMPT,
    )
    v = sale["v"]
    assert Violation.objects.for_user(sale["seller"]).filter(pk=v.pk).exists()
    client.force_login(sale["seller"])
    assert client.get(reverse("violation_detail", args=[v.pk])).status_code == 200
    assert "Notice sent" in client.get(reverse("my_history")).content.decode()
    # Never one sent after the sale was recorded.
    later = services.report(
        lot=sale["lot"], category="parking", description="Fictional", actor=sale["board"]
    )
    services.VIOLATION.apply(later, "send_notice", actor=sale["board"])
    assert not Violation.objects.for_user(sale["seller"]).filter(pk=later.pk).exists()


def test_open_and_closed_go_by_what_the_seller_reads(sale):
    """#746 points 2 and 20: the lists' Open filter and the yearly summary."""
    v, seller = sale["v"], sale["seller"]
    _sell(sale)
    v = services.VIOLATION.apply(_fresh(v), "send_notice", actor=sale["board"])
    services.VIOLATION.apply(v, "dismiss", actor=sale["board"], note="Moot (test)")
    states = ("open", "noticed", "responded", "hearing")

    def still_open(user):
        rows = Violation.objects.for_user(user)
        return rows.filter(services.open_as_read(user, states)).exists()

    assert still_open(seller) and not still_open(sale["buyer"]) and not still_open(sale["board"])


def test_the_sellers_yearly_summary_keeps_their_notice_as_it_stood():
    """#746 point 2, in the year's summary; the buyer's outcome is not theirs."""
    day = datetime.datetime(2026, 6, 15, 15, tzinfo=datetime.UTC)
    with time_machine.travel(day) as clock:
        by, lot = make_member(board=True), LotFactory()
        seller = make_member(lots=[lot], since=days_ago(400))
        v = services.report(lot=lot, category="parking", description="Fictional", actor=by)
        services.VIOLATION.apply(v, "send_notice", actor=by)
        clock.move_to(day + datetime.timedelta(days=10))
        community.transfer_lot(
            lot, new_owners=[make_member().person], actor=by, contribution=EXEMPT
        )
        services.VIOLATION.apply(_fresh(v), "send_notice", actor=by)
        services.VIOLATION.apply(_fresh(v), "dismiss", actor=by, note="Moot (test)")
        (row,) = yearly_summary.for_owner(seller, lot, 2026).violations
    assert row["violation"].state == ViolationState.NOTICED
    assert row["opened"] == datetime.date(2026, 6, 15)


def test_the_sale_note_is_written_from_the_record_as_it_is_then(sale):
    """#746 point 25: a date changed after the pass read the notice is in the note."""
    from core.models import WorkflowEvent

    stale = _fresh(sale["v"])
    moved = sale["v"].cure_by + datetime.timedelta(days=30)
    with system_access("t"):
        Violation.objects.filter(pk=stale.pk).update(cure_by=moved)
        Ownership.objects.filter(lot=sale["lot"]).update(end_date=today())
        assert services._restart_for_buyer(stale) == 1
    note = WorkflowEvent.objects.filter(object_id=str(stale.pk), action="home_sold").get().note
    assert f"{moved:%B} {moved.day}, {moved.year}" in note


# --- What else a sale touches --------------------------------------------------------------


def test_an_owner_who_stays_gets_no_letter_for_new_owners(monkeypatch):
    """#746 point 14: an earlier co-owner had left before the spouse was added."""
    from community import welcome_letter

    monkeypatch.setattr(welcome_letter, "after_sale_enabled", lambda: True)
    lot = LotFactory()
    left, stays = (make_member(lots=[lot], since=days_ago(400)) for _ in range(2))
    with system_access("t"):
        gone = Ownership.objects.get(lot=lot, person__user=left)
    community.end_ownership(gone, end_date=days_ago(100), actor=SYSTEM)
    added = community.transfer_lot(lot, new_owners=[stays.person, PersonFactory()], actor=SYSTEM)
    assert [community.letter_after_sale(o) for o in added] == [False, False]
    # A sale all the same when nobody stays, also to somebody who owned it once.
    with time_machine.travel(timezone.now() + datetime.timedelta(days=2)):
        (bought,) = community.transfer_lot(
            lot, new_owners=[left.person], actor=SYSTEM, contribution=EXEMPT
        )
        assert community.letter_after_sale(bought)


def test_the_sellers_waiting_requests_close_with_the_sale(
    mailoutbox, django_capture_on_commit_callbacks
):
    """#706 point 9: they could only be declined by hand, one by one."""
    lot, other = LotFactory(), LotFactory()
    seller, neighbor = make_member(lots=[lot]), make_member(lots=[other])
    asked = {}
    for user, home in ((seller, lot), (neighbor, other)):
        account = Account.objects.unscoped("t").get(lot=home, closed_on__isnull=True)
        asked[user.pk] = community.request_account_change(
            account, action="add", name="Pat Example", kind="tenant", no_login=True, actor=user
        )
    board = make_member(board=True)
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(lot, new_owners=[PersonFactory()], actor=board, contribution=EXEMPT)
    with system_access("t"):
        mine = AccountChangeRequest.objects.get(pk=asked[seller.pk].pk)
        theirs = AccountChangeRequest.objects.get(pk=asked[neighbor.pk].pk)
    assert (mine.state, mine.decided_by, mine.decision_note) == (
        "declined",
        board,
        community.HOME_SOLD_NOTE,
    )
    assert theirs.state == "pending"
    event = AuditEvent.objects.filter(action="account.change_decided").get()
    assert event.metadata["decision"] == "declined"
    assert [m.to for m in mailoutbox if "account change was declined" in m.subject] == [
        [seller.email]
    ]


def test_a_sale_dated_ahead_closes_the_sellers_requests_on_its_day(mailoutbox):
    """SIR-001: they were declined at once, though the sellers owned the home until then."""
    lot, board = LotFactory(), make_member(board=True)
    seller = make_member(lots=[lot])
    account = Account.objects.unscoped("t").get(lot=lot, closed_on__isnull=True)

    def ask(name):
        return community.request_account_change(
            account, action="add", name=name, kind="tenant", no_login=True, actor=seller
        ).pk

    def states():
        with system_access("t"):
            rows = AccountChangeRequest.objects.filter(pk__in=asked).order_by("pk")
            return [r.state for r in rows]

    asked = [ask("Pat Example")]
    community.transfer_lot(
        lot,
        new_owners=[PersonFactory()],
        transfer_date=today() + datetime.timedelta(days=20),
        actor=board,
        contribution=EXEMPT,
    )
    asked.append(ask("Robin Example"))  # still theirs to ask
    asked.append(
        community.request_account_change(
            account,
            action="transfer",
            name="Sam Example",
            settlement_date=today() + datetime.timedelta(days=20),
            actor=seller,
        ).pk
    )
    assert community.close_sold_account_requests() == 0
    assert states() == ["pending"] * 3
    with time_machine.travel(timezone.now() + datetime.timedelta(days=20)):
        from arc.tasks import arc_deemed_approvals

        arc_deemed_approvals(0)
        assert states() == ["declined", "declined", "approved"]  # the sale was recorded
        assert community.close_sold_account_requests() == 0


def test_a_sale_and_a_decision_take_the_home_before_the_request():
    """SIR-505: each took them in the other's order, and could wait for the other for ever."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    lot = LotFactory()
    seller = make_member(lots=[lot])
    account = Account.objects.unscoped("t").get(lot=lot, closed_on__isnull=True)
    change = community.request_account_change(
        account, action="add", name="Pat Example", kind="tenant", no_login=True, actor=seller
    )
    with CaptureQueriesContext(connection) as ran:
        community.decide_account_change(change, approve=False, actor=make_member(board=True))
    held = [q["sql"] for q in ran if "FOR UPDATE" in q["sql"]]
    home, request = (
        next(n for n, sql in enumerate(held) if f'FROM "{model._meta.db_table}"' in sql)
        for model in (Lot, AccountChangeRequest)
    )
    assert home < request


@pytest.mark.parametrize("feature", [True, False], ids=["codes on", "codes off"])
def test_phone_codes_count_as_a_way_to_sign_in_only_while_they_are_on(monkeypatch, feature):
    """SIR-508."""
    from accounts import phone_signin

    user = make_member()
    monkeypatch.setattr(community, "_signs_in_already", lambda person: True)
    monkeypatch.setattr("accounts.auth.has_strong_authenticator", lambda user: False)
    monkeypatch.setattr(phone_signin, "method_of", lambda user: object())
    monkeypatch.setattr(phone_signin, "feature_on", lambda: feature)
    assert community.needs_sign_in_reset(user.person) is not feature


@pytest.mark.parametrize("working", [True, False], ids=["signs in", "needs a reset"])
def test_the_approval_says_when_a_login_can_no_longer_sign_in(monkeypatch, working):
    """#746 point 15: it said they sign in with the login they already have."""
    from accounts import services as accounts_services
    from community import account_views

    user = make_member()
    monkeypatch.setattr(accounts_services, "setup_again_refusal", lambda person: "had a passkey")
    monkeypatch.setattr("accounts.auth.has_strong_authenticator", lambda user: working)
    change = AccountChangeRequest(
        action="add", email=user.email, person=user.person, invitation_sent=None
    )
    assert change.adds_person and change.will_invite
    level, words = account_views._approved_message(change)
    assert level == ("success" if working else "warning")
    assert ("sign-in reset" in words) is not working


def test_the_importer_is_not_another_row_while_their_own_is_in_the_file():
    """#746 point 5: their own row carries another address, or none."""
    user, me = _importer()
    result = _check_as(
        user,
        "5,110 Fictional Lane,Casey Imaginary,home@example.com,2018-01-05,",
        "9,118 Fictional Lane,Morgan Imaginary,,2019-06-14,",
    )
    notes = " ".join(str(n) for n in result.notes)
    assert ri.YOURS_BY_EMAIL.format(name="Casey Imaginary") not in notes
    assert not result.problems
    ri.write(result, actor=user, request=None)
    with system_access("t"):
        casey = Ownership.objects.active().get(lot__number=5).person
    assert casey.pk != me.pk and not casey.email


# --- Months charged again (#775) ------------------------------------------------------------


def test_an_old_page_never_charges_a_month_that_was_reversed_twice(dues_w):
    """Point 6."""
    entry = _reversed(dues_w)
    second = ledger.charge_month_again(entry, actor=dues_w["board"])
    ledger.reverse_entry(second, reason="Meant to stay", actor=dues_w["board"])
    with pytest.raises(ledger.LedgerError, match="Open the page again"):
        ledger.charge_month_again(entry, actor=dues_w["board"])
    assert ledger.balance(dues_w["home"].pk) == 0
    assert ledger.charge_month_again(second, actor=dues_w["board"]).again == 2


def test_a_first_prorated_month_is_placed_by_the_day_the_owner_started():
    """Point 7: charging it again and a later correction of the dates use one day."""
    day = datetime.date
    bought = [(7, day(2026, 10, 12), None)]
    assert accounts.day_charged_again(bought, "2026-10") == day(2026, 10, 12)
    assert accounts.day_charged_again(bought, "2026-11").day <= 12
    owned = [(7, day(2026, 1, 1), None)]
    assert accounts.day_charged_again(owned, "2026-10") < day(2026, 10, 12)
    # A home that stood without an owner for a while: the month stays with the seller.
    gap = [(7, day(2026, 1, 1), day(2026, 9, 28)), (8, day(2026, 10, 12), None)]
    assert accounts.day_charged_again(gap, "2026-10") < day(2026, 10, 12)


def test_the_fiscal_year_budget_and_month_close_take_one_lock(dues_w, monkeypatch):
    """Point 8: a change saved in the same moment as the first budget slipped past the check."""
    taken = []
    real = periods.lock_books
    monkeypatch.setattr(periods, "lock_books", lambda: taken.append(1) or real())
    profile = CommunityProfile.get()
    community.update_profile(
        legal_name=profile.legal_name, fiscal_year_start_month=7, actor=dues_w["board"]
    )
    assert taken
    taken.clear()
    from governance.tests.test_board_agenda import _budget

    ledger.adopt_budget(_budget(dues_w["board"]), actor=dues_w["board"])
    assert taken


# --- Search (#775 point 5) -----------------------------------------------------------------


def test_an_older_message_is_found_behind_many_of_an_earlier_owner(monkeypatch):
    from arc.models import ArcRequest
    from comms.models import ThreadMessage

    lot = LotFactory()
    owner = make_member(lots=[lot])
    with system_access("t"):
        req = ArcRequest.objects.create(
            lot=lot, applicant=owner.person, title="Fence", description="Fictional"
        )
    now = timezone.now()
    ThreadMessage.objects.bulk_create(
        ThreadMessage(
            subject_kind="arc",
            subject_id=req.pk,
            author=owner,
            body="tapir, their own" if n == 119 else "tapir",
            created_at=now - datetime.timedelta(hours=n),
        )
        for n in range(120)
    )

    def visible(kind, subjects, user, q, rows, title, access):
        return [m.body for m in rows if m.body != "tapir"]  # the others: an earlier owner's

    monkeypatch.setattr(search, "_visible_messages", visible)
    subjects = ArcRequest.objects.for_user(owner)
    found = search.thread_results("arc", subjects, owner, "tapir", title=str)
    assert found == ["tapir, their own"]
