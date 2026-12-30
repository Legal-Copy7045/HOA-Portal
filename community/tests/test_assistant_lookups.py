"""The help assistant's live lookups (D-ASSISTANT-LOOKUPS, owner 2026-12-29: "Both"): owners'
violations, payments, to-dos, events, votes, decisions and the community's money, and the
board's past due homes, bills, one home, violations, requests, insurance and inspections. The
AI names the kind of question only; each answer mirrors a page: its permission, its feature
switch, its scoping and its recusal."""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from community import assistant, assistant_board, assistant_lookups, assistant_mine
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant_mine import _arc, _ask
from core import features
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger

pytestmark = pytest.mark.django_db

BOARD = sorted(assistant_board.ANSWERS)


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


@pytest.fixture
def lot():
    return LotFactory(number=912, street_address="165 Orchard Way")


@pytest.fixture
def owner(lot):
    return make_member(lots=[lot])


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(number=930, street_address="2 Hill Road")])


def _request(user, mode="board"):
    from core import navigation

    request = RequestFactory().get("/")
    request.user, request.session = user, {}
    if navigation.has_toggle(assistant_mine.policy.roles_for(user).groups):
        request.session["_mode"] = mode
        patcher = mock.patch("core.navigation.current_mode", return_value=mode)
        patcher.start()
        request.stop = patcher.stop
    return request


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    mock.patch.stopall()


def _get(intent, user, question="", mode="board"):
    return assistant_mine.answer(intent, user, _request(user, mode), question)


def _text(mine) -> str:
    return "\n".join([mine.heading, *(line.text for line in mine.lines)])


def _violation(lot, state="noticed", category="other", **extra):
    from compliance.models import Violation

    with system_access("test"):
        return Violation.objects.create(
            lot=lot,
            category=category,
            description="Trash cans at the curb",
            state=state,
            reported_by=make_member(board=True),
            noticed_at=timezone.now() if state != "open" else None,
            **extra,
        )


def _owner_request(lot, owner, subject="Streetlight out", **extra):
    from operations.models import OwnerRequest

    return OwnerRequest.objects.create(
        lot=lot,
        requested_by=owner,
        request_type="maintenance",
        subject=subject,
        description="Dark for a week.",
        **extra,
    )


def _charge(lot, cents=12345, days=0):
    return ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description="Test charge",
        posted_on=timezone.localdate() - datetime.timedelta(days=days),
        actor=SYSTEM,
    )


# --- Plain questions are answered at once --------------------------------------------------------


@pytest.mark.parametrize(
    "question,intent",
    [
        ("Do I have a violation?", "my_violations"),
        ("What are my open violations?", "my_violations"),
        ("Are there any violations on my home?", "my_violations"),
        ("Did my last payment go through?", "my_payments"),
        ("Have you received my payment?", "my_payments"),
        ("What do I still need to do?", "waiting"),
        ("What needs doing?", "waiting"),
        ("What's happening this weekend?", "events"),
        ("Any events next month?", "events"),
        ("What's on the calendar?", "events"),
        ("When does voting close?", "open_votes"),
        ("Is there an open survey?", "open_votes"),
        ("What are the latest announcements?", "announcements"),
        ("What did the board decide last month?", "decisions"),
        ("How much is in reserves?", "funds"),
        ("How much do we have in the bank?", "funds"),
        ("Are we over budget?", "budget_status"),
        ("Which homes are past due?", "past_due"),
        ("Who hasn't paid?", "past_due"),
        ("What bills are unpaid?", "unpaid_bills"),
        ("What does lot 12 have open?", "home"),
        ("What's open on lot #12?", "home"),
        ("How much does 165 Orchard Way owe?", "home"),
        ("Is lot 12 past due?", "home"),
        ("Who owns lot 12?", "home"),
        ("Which violations are open?", "violations"),
        ("What requests are open?", "owner_requests"),
        ("Whose insurance is expiring?", "vendor_insurance"),
        ("When is the next inspection?", "inspections"),
        # As before: a rule or a how-to is never a lookup, and "my" stays the person's own.
        ("What is my balance?", "balance"),
        ("What do we owe?", "balance"),
        ("What happens if I get a violation?", None),
        ("How do I vote?", None),
        ("How is the budget set?", None),
        ("How big can a shed be on lot 12?", None),
        ("Can I appeal a violation?", None),
        ("What is a reserve fund for?", None),
    ],
)
def test_a_plain_question_is_known_without_the_ai(question, intent):
    assert assistant_mine.quick_intent(question) == intent


def test_a_plain_question_never_calls_the_ai_and_uses_no_question(on, owner, lot):
    from community.models import AssistantUse

    _violation(lot)
    with mock.patch("core.ai.answer_question") as ai:
        got = assistant.ask("Do I have a violation?", actor=owner, request=_request(owner))
    ai.assert_not_called()
    assert got.outcome == "mine" and "Notice" in _text(got.mine)
    assert not AssistantUse.objects.exists()


# --- The person's own ---


def test_my_violations_are_my_homes_notices_only(owner, lot):
    mine = _violation(lot, cure_by=timezone.localdate() + datetime.timedelta(days=9))
    _violation(lot, state="open", category="parking")  # not sent yet: internal
    _violation(LotFactory(), category="parking")
    got = _get("my_violations", owner)
    assert [line.url for line in got.lines] == [reverse("violation_detail", args=[mine.pk])]
    assert "to fix by" in got.lines[0].text and not got.board


def test_a_seller_and_a_buyer_never_read_each_others_notices(lot):
    from community import services

    seller = make_member(
        lots=[lot, LotFactory()], since=timezone.localdate() - datetime.timedelta(days=900)
    )
    old = _violation(lot, state="cured")
    buyer = make_member()
    services.transfer_lot(
        lot, new_owners=[buyer.person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    from compliance.models import Violation

    with system_access("test"):
        Violation.objects.filter(pk=old.pk).update(
            noticed_at=timezone.now() - datetime.timedelta(days=100),
            created_at=timezone.now() - datetime.timedelta(days=100),
        )
    new = _violation(lot)
    assert _text(_get("my_violations", buyer)).count("notice") == 1  # the heading alone
    assert [x.url for x in _get("my_violations", buyer).lines] == [
        reverse("violation_detail", args=[new.pk])
    ]
    # The seller still has a home here: only that one's notices, none.
    assert "no open violation" in _text(_get("my_violations", seller))


def test_my_payments_say_what_went_through_and_what_was_taken_back(owner, lot):
    day = timezone.localdate()
    ledger.record_payment(lot=lot, amount_cents=5000, received_on=day, actor=SYSTEM)
    second = ledger.record_payment(lot=lot, amount_cents=7000, received_on=day, actor=SYSTEM)
    other = LotFactory()
    make_member(lots=[other])
    ledger.record_payment(lot=other, amount_cents=99900, received_on=day, actor=SYSTEM)
    text = _text(_get("my_payments", owner))
    assert text.index("$70.00 was received") < text.index("$50.00 was received")
    assert "$999.00" not in text
    ledger.reverse_entry(second, reason="Returned by the bank", actor=SYSTEM)
    text = _text(_get("my_payments", owner))
    assert "$70.00 on" in text and "was taken back" in text and "$50.00 was received" in text


def test_a_bank_payment_on_its_way_is_said_so(owner, lot):
    row = {"base_cents": 4200, "started": timezone.now()}
    with mock.patch("payments.bank_status.processing", return_value=[row]):
        assert "$42.00 started" in _text(_get("my_payments", owner))


def test_the_to_do_list_is_the_side_the_person_is_on(board):
    from core import my_items

    items = [
        SimpleNamespace(title="Pay your dues", detail="", url="/a/", side="home"),
        SimpleNamespace(title="Approve an invoice", detail="", url="/b/", side="board"),
    ]
    with mock.patch.object(my_items, "items_for_request", return_value=items):
        home, work = _get("waiting", board, mode="home"), _get("waiting", board)
    assert "Pay your dues" in _text(home) and "Approve" not in _text(home) and not home.board
    assert "Approve" in _text(work) and "Pay your dues" not in _text(work) and work.board


def test_closed_requests_come_when_asked_for(owner, lot):
    _owner_request(lot, owner, "Old question", state="closed")
    assert "Old question" not in _text(_get("my_requests", owner))
    assert "Old question" in _text(_get("my_requests", owner, "show my closed requests"))


# --- The community's ---


def _event(title, days, audience="members", **extra):
    from comms.models import Event

    return Event.objects.create(
        title=title,
        starts_at=timezone.now() + datetime.timedelta(days=days),
        audience=audience,
        created_by=make_member(board=True),
        **extra,
    )


def test_events_are_those_the_person_may_see(owner, board):
    from governance.models import Meeting

    _event("Yard sale", 3)
    _event("Board workshop", 4, audience="board")
    _event("Called off picnic", 5, cancelled=True)
    Meeting.objects.create(
        title="Closed session",
        kind="executive",
        starts_at=timezone.now() + datetime.timedelta(days=2),
        created_by=board,
    )
    text = _text(_get("events", owner))
    assert "Yard sale" in text
    for hidden in ("Board workshop", "Called off", "Closed session"):
        assert hidden not in text
    text = _text(_get("events", board))
    assert "Board workshop" in text and "Closed session" in text
    assert "Closed session" not in _text(_get("events", board, mode="home"))


@pytest.mark.parametrize(
    "words,first,last",
    [  # 2026-12-30 is a Wednesday
        ("what's on this weekend?", "2027-01-02", "2027-01-03"),
        ("next weekend", "2027-01-09", "2027-01-10"),
        ("this week", "2026-12-30", "2027-01-03"),
        ("next week", "2027-01-04", "2027-01-10"),
        ("today", "2026-12-30", "2026-12-30"),
        ("this month", "2026-12-30", "2026-12-31"),
        ("next month", "2027-01-01", "2027-01-31"),
    ],
)
def test_the_days_a_question_is_about(words, first, last):
    got = assistant_lookups.coming_days(words, datetime.date(2026, 12, 30))
    assert (str(got[0]), str(got[1])) == (first, last)


def test_on_a_sunday_this_weekend_is_today():
    day = datetime.date(2027, 1, 3)
    assert assistant_lookups.coming_days("this weekend", day)[:2] == (day, day)


def test_last_month_is_the_whole_month_before():
    got = assistant_lookups.past_days("last month", datetime.date(2027, 3, 31))
    assert [str(d) for d in got[:2]] == ["2027-02-01", "2027-02-28"]


def test_open_votes_never_show_a_draft_or_a_count(owner, board):
    from governance.models import Vote

    def vote(title, status):
        return Vote.objects.create(
            title=title,
            kind="formal",
            status=status,
            closes_at=timezone.now() + datetime.timedelta(days=5),
            created_by=board,
        )

    vote("Repaint the sign", "open")
    vote("A draft question", "draft")
    for user in (owner, board):
        text = _text(_get("open_votes", user))
        assert "Repaint the sign" in text and "vote by" in text
        assert "draft question" not in text and "%" not in text


def test_announcements_leave_out_the_boards_own_and_those_taken_down(owner):
    from comms.models import Announcement, AnnouncementChange

    by = make_member(board=True)
    Announcement.objects.create(title="Road work", body="b", published_by=by)
    Announcement.objects.create(title="Board only", body="b", audience="board", published_by=by)
    gone = Announcement.objects.create(title="Wrong date", body="b", published_by=by)
    AnnouncementChange.objects.create(announcement=gone, taken_down=True, by=by)
    text = _text(_get("announcements", owner))
    assert "Road work" in text and "Board only" not in text and "Wrong date" not in text


def _resolution(number, title, day, by):
    from governance.models import Resolution

    return Resolution.objects.create(
        number=number, kind="resolution", title=title, text="t", adopted_on=day, recorded_by=by
    )


def test_decisions_are_the_adopted_ones_of_the_days_asked_about(owner, board):
    today = timezone.localdate()
    _resolution("2026-01", "Snow removal", today, board)
    _resolution("2020-01", "Old policy", datetime.date(2020, 2, 1), board)
    assert {"Snow removal", "Old policy"} <= {
        t for t in ("Snow removal", "Old policy") if t in _text(_get("decisions", owner))
    }
    text = _text(_get("decisions", owner, "What did the board decide this month?"))
    assert "Snow removal" in text and "Old policy" not in text


def test_the_last_meetings_motions_are_the_boards_and_private_ones_only_counted(owner, board):
    draft = {
        "public": [
            {
                "item": SimpleNamespace(pk=1, title="Mowing contract"),
                "decision": {"outcome": "Adopted"},
            }
        ],
        "private": [{"item": SimpleNamespace(pk=2, title="A home's hearing"), "decision": None}],
        "without_meeting": [],
    }
    from governance.models import Meeting

    Meeting.objects.create(
        title="December meeting",
        kind="board",
        starts_at=timezone.now() - datetime.timedelta(days=1),
        created_by=board,
    )
    with mock.patch("governance.agenda.minutes_draft", return_value=draft) as read:
        got = _get("decisions", board)
        assert read.call_args.kwargs == {"viewer": board}
        text = _text(got)
        assert "Mowing contract: Adopted" in text and got.board
        assert "hearing" not in text and "1 item" in text
        assert "Mowing" not in _text(_get("decisions", board, mode="home"))
        assert "Mowing" not in _text(_get("decisions", owner))


def test_owners_see_only_the_money_their_own_page_shows(owner):
    from ledger import owner_finance

    fund = SimpleNamespace(
        reserve=1000000, operating=250000, percent_funded=40, source_label="From the books"
    )
    for key in ("owner_finance_dashboard", "finance_insights", "reserves", "owner_budget"):
        features.set_feature(key, False, actor=SYSTEM)
    with mock.patch.object(owner_finance, "fund_balances", return_value=fund):
        assert _get("funds", owner) is None and _get("budget_status", owner) is None
        features.set_feature("reserves", True, actor=SYSTEM)
        assert _get("funds", owner) is None  # no plan adopted: the page shows no reserve
        with mock.patch("ledger.reserve_plan.latest_snapshot", return_value=object()):
            text = _text(_get("funds", owner))
        assert "$10,000.00" in text and "40%" in text and "Operating" not in text
        features.set_feature("finance_insights", True, actor=SYSTEM)
        assert "Operating fund: $2,500.00" in _text(_get("funds", owner))


def test_the_budget_so_far_names_the_lines_over_it(owner, board):
    row = {
        "label": "Mowing",
        "over": True,
        "in_budget": True,
        "actual": 90000,
        "budget_ytd": 50000,
        "annual": 60000,
    }
    progress = {
        "source": "live",
        "months_done": 10,
        "through": datetime.date(2026, 10, 1),
        "groups": [{"title": "Money out", "total": row, "rows": [row]}],
        "expense": [row],
        "basis_line": "",
        "counted_from": [],
    }
    features.set_feature("owner_budget", True, actor=SYSTEM)
    with mock.patch("ledger.insights.budget_progress", return_value=progress):
        for user in (owner, board):
            text = _text(_get("budget_status", user))
            assert "Mowing, $900.00 against $500.00" in text and "through October" in text
    assert "nothing to compare" in _text(_get("budget_status", owner))


def test_the_budget_answer_names_spending_without_a_line_and_months_left_out(owner):
    def row(actual, in_budget):
        return {
            "label": "Mowing",
            "over": False,
            "in_budget": in_budget,
            "actual": actual,
            "budget_ytd": 50000,
            "annual": 60000,
        }

    progress = {
        "source": "live",
        "months_done": 10,
        "through": datetime.date(2026, 10, 1),
        "groups": [],
        "expense": [row(51000, True), row(7000, False)],
        "basis_line": "",
        "counted_from": [
            {"what": "money out", "day": datetime.date(2026, 7, 1)},
            {"what": "money in", "day": None},
        ],
    }
    features.set_feature("owner_budget", True, actor=SYSTEM)
    with mock.patch("ledger.insights.budget_progress", return_value=progress):
        text = _text(_get("budget_status", owner))
    assert "more than 5% over" in text and "plans nothing: $70.00" in text
    assert "money out begin in July 2026" in text and "money in haven't begun" in text


# --- The board's ---


@pytest.mark.parametrize("intent", BOARD)
def test_only_the_boards_view_reads_the_boards_lists(intent, owner, board):
    """An owner never, whatever the AI says the question is; a board member in Homeowner Mode
    is told where to ask."""
    question = "lot 912"
    assert _get(intent, owner, question) is None
    assert _get(intent, make_member(roles=["arc_reviewer"], lots=[LotFactory()]), question) is None
    assert _get(intent, board, question, mode="home") is None
    assert "Board Mode" in _text(assistant_mine.instead(board, intent, _request(board, "home")))
    assert assistant_mine.instead(owner, intent, _request(owner)) is None
    assert assistant_mine.answer(intent, board, None, question) is None  # no page, no view
    got = _get(intent, board, question)
    assert got is not None and got.board and got.lines


@pytest.mark.parametrize("intent", BOARD)
def test_each_board_list_needs_its_pages_permission(intent, board):
    with mock.patch("core.policy.can", return_value=False):
        assert assistant_board.ANSWERS[intent](board, None, "lot 912") is None


def test_past_due_homes_with_the_biggest_first(board, lot, owner):
    _charge(lot, 30000, days=70)
    small = LotFactory(street_address="9 Orchard Way")
    make_member(lots=[small])
    _charge(small, 1000, days=70)
    paid_up = LotFactory(street_address="1 Quiet Court")
    make_member(lots=[paid_up])
    got = _get("past_due", board)
    text = _text(got)
    assert "2 homes with something open over 30 days, $310.00" in text and "Quiet Court" not in text
    assert text.index("165 Orchard Way: $300.00") < text.index("9 Orchard Way: $10.00")
    assert got.lines[1].url == reverse("lot_ledger", args=[lot.pk])


def test_the_boards_next_step_is_never_told_to_the_member_whose_home_it_is(board, lot):
    from ledger import collection_policy as cp

    own = make_member(board=True, lots=[lot])
    _charge(lot, 30000, days=70)
    line = SimpleNamespace(past_due_cents=30000, status="Letter 2 waits")
    with (
        mock.patch.object(cp, "active", return_value=True),
        mock.patch.object(cp, "timelines", return_value={lot.pk: line}),
    ):
        assert "Letter 2 waits" in _text(_get("past_due", board))
        assert "Letter 2" not in _text(_get("past_due", own))


def test_unpaid_bills_list_each_bill_oldest_first(board):
    from operations.models import ExpenseCategory, Invoice, Vendor

    today = timezone.localdate()
    kind = ExpenseCategory.objects.first() or ExpenseCategory.objects.create(name="Grounds")
    vendor = Vendor.objects.create(name="Hillcrest Mowing")
    for number, days in (("A1", 5), ("A2", -20)):
        Invoice.objects.create(
            vendor=vendor,
            number=number,
            amount_cents=12500,
            invoice_date=today - datetime.timedelta(days=30),
            due_date=today + datetime.timedelta(days=days),
            description="Mowing",
            category=kind,
            state="pending_approval",
            entered_by=board,
        )
    got = _get("unpaid_bills", board)
    text = _text(got)
    assert "$250.00 in all" in text
    assert text.index("was due") < text.index(", due ")
    assert all("/finance/invoices/" in line.url for line in got.lines if "Mowing" in line.text)


def test_one_home_shows_its_own_matters_and_no_other(board, lot, owner):
    _charge(lot, 4200)
    _violation(lot, category="parking")
    _owner_request(lot, owner, "Leaning post")
    _arc(lot, owner, "Garden shed")
    other = LotFactory(number=913, street_address="167 Orchard Way")
    neighbor = make_member(lots=[other])
    _owner_request(other, neighbor, "Neighbor's matter")
    for question in ("What does lot 912 have open?", "What's going on at 165 orchard way?"):
        text = _text(_get("home", board, question))
        assert "165 Orchard Way (Lot 912)" in text and "$42.00" in text
        assert "Leaning post" in text and "Garden shed" in text and "Violation: " in text
        assert owner.person.display_name in text
        assert "Neighbor" not in text


def test_a_recused_member_reads_only_the_number_of_a_home_change_request(lot, owner):
    req = _arc(lot, owner, "Garden shed")
    me = make_member(board=True, lots=[LotFactory()])
    with mock.patch("arc.services.is_recused", return_value=True):
        text = _text(_get("home", me, "lot 912"))
    assert f"ARC-{req.pk}" in text and "Garden shed" not in text


def test_a_home_that_isnt_named_or_could_be_two_is_asked_about(board, lot):
    LotFactory(number=165, street_address="3 Elm Court")
    assert "Which home?" in _text(_get("home", board, "What does it have open?"))
    text = _text(_get("home", board, "What does house 165 have open?"))
    assert "Which home?" in text and "Lot 912" in text and "Lot 165" in text
    assert "Which home?" in _text(_get("home", board, "lot 999"))


def test_the_lot_number_is_read_by_the_portal_and_never_sent(on, board, lot, owner):
    question = "Could you please tell me everything about lot 912 for tonight?"
    got, sent = _ask(question, board, "home", _request(board))
    assert "165 Orchard Way (Lot 912)" in got.mine.heading
    assert "912" not in sent["question"] and "Orchard" not in str(sent)


def test_violations_and_requests_list_the_open_ones(board, lot, owner):
    _violation(lot)
    _violation(lot, state="cured", category="parking")
    _owner_request(lot, owner)
    _owner_request(lot, owner, "Settled", state="closed")
    assert "165 Orchard Way: Other" in _text(_get("violations", board))
    assert len(_get("violations", board).lines) == 1
    text = _text(_get("owner_requests", board))
    assert "165 Orchard Way: Streetlight out" in text and "Settled" not in text


def test_vendor_insurance_lists_what_ended_or_ends_soon(board):
    from operations.models import Vendor

    today = timezone.localdate()
    for name, days, active in (
        ("Ended Co", -1, True),
        ("Soon Co", 20, True),
        ("Later Co", 200, True),
        ("Gone Co", -5, False),
    ):
        Vendor.objects.create(
            name=name,
            active=active,
            insurance_expires_on=today + datetime.timedelta(days=days),
        )
    text = _text(_get("vendor_insurance", board))
    assert text.index("Ended Co: ended") < text.index("Soon Co: ends")
    assert "Later Co" not in text and "Gone Co" not in text


def test_the_boards_figures_never_go_into_a_request(client, on, board, lot, owner):
    """A request a member sends is read by others of their home too."""
    from community import assistant_views

    _charge(lot, 30000, days=70)
    got = assistant.Answer("mine", mine=_get("past_due", board))
    text = assistant_views._answer_text(got)
    assert "Homes past due" in text and assistant_views.BOARD_FIGURES in text
    assert "165 Orchard" not in text and "$" not in text


def test_the_page_draws_the_answer_and_keeps_the_boards_figures_to_itself(client, on, board, lot):
    from community import assistant_views

    _charge(lot, 30000, days=70)
    client.force_login(board)
    with mock.patch("core.navigation.current_mode", return_value="board"):
        page = client.post(
            reverse("assistant_ask"), {"question": "Which homes are past due?"}, follow=True
        ).content.decode()
        history = client.session[assistant_views.HISTORY_KEY]
    assert "165 Orchard Way: $300.00" in page and "Open Collections" in page
    assert "165 Orchard" not in str(history) and "$" not in str(history)
    with mock.patch("core.navigation.current_mode", return_value="home"):
        page = client.post(reverse("assistant_ask"), {"question": "Which homes are past due?"})
    assert "Board Mode" in page.content.decode() and "$300" not in page.content.decode()


def test_one_homes_heading_never_goes_into_a_request(board, lot):
    from community import assistant_views

    got = assistant.Answer("mine", mine=_get("home", board, "lot 912"))
    text = assistant_views._answer_text(got)
    assert "One home" in text and "912" not in text and "Orchard" not in text


@pytest.mark.parametrize("intent", ["events", "next_meeting", "decisions", "announcements"])
def test_what_the_boards_view_adds_never_goes_into_a_request(intent, board):
    assert _get(intent, board).board
    home = _get(intent, board, mode="home")
    assert home is None or home.board  # the board's own events are listed in either mode


def test_an_owners_events_may_go_into_their_request(owner):
    assert not _get("events", owner).board and not _get("announcements", owner).board


def test_only_the_open_requests_when_open_is_said(owner, lot):
    _owner_request(lot, owner, "Old question", state="closed")
    assert "Old question" not in _text(_get("my_requests", owner, "show me all my open requests"))
    assert "Old question" in _text(_get("my_requests", owner, "my open and closed requests"))


@pytest.mark.parametrize(
    "words",
    [
        "Can I build a fence on my property 6 feet tall?",
        "Is a second property allowed?",
        "removed from the Property 10 days after notice",
        "the Property ten (10) days after",
        "a Property 30-day notice",
        "Can I keep on my property 3 dogs?",
        "Section 3, Right of Way",
        "By June 1, owners place bins out",
        "Is a 10-foot dog run allowed?",
    ],
)
def test_a_measure_after_property_is_no_home(words):
    assert assistant.scrub(words) == words


@pytest.mark.parametrize(
    "address", ["165, Orchard Way", "165-Orchard Way", "165. orchard way", "(165) Orchard"]
)
def test_an_address_goes_however_it_is_typed(board, lot, address):
    question = f"What does {address} owe?"
    assert "165" not in assistant.scrub(question)
    assert assistant_board.homes_named(board, question) == [lot]


def test_an_executive_session_is_never_in_a_request(board):
    from community import assistant_views
    from governance.models import Meeting

    Meeting.objects.create(
        title="A hearing",
        kind="executive",
        starts_at=timezone.now() + datetime.timedelta(days=1),
        created_by=board,
    )
    for intent in ("events", "next_meeting"):
        got = _get(intent, board)
        assert "A hearing" in _text(got)
        assert "A hearing" not in assistant_views._answer_text(assistant.Answer("mine", mine=got))
        assert "A hearing" not in _text(_get(intent, board, mode="home"))


@pytest.mark.parametrize("word", ["lot", "Lot #", "home", "house", "property", "unit", "lot no. "])
def test_every_wording_that_names_a_home_is_taken_out_before_the_ai(board, lot, word):
    question = f"What does {word} 912 have open?"
    assert "912" not in assistant.scrub(question)
    assert assistant_board.homes_named(board, question) == [lot]


@pytest.mark.parametrize(
    "question",
    ["What's going on at 7 tonight?", "What's open on 25 december?", "What's going on at 9 am"],
)
def test_a_time_or_a_date_is_no_address(question, board, lot, owner):
    assert assistant_mine.quick_for(board, question) is None
    assert assistant_mine.quick_for(owner, question) is None
    assert assistant_mine.quick_for(board, "What's going on at 165 orchard way?") == "home"
    assert assistant_mine.quick_for(board, "What does lot 77 have open?") == "home"


def test_a_whole_address_tells_two_streets_apart(board):
    court = LotFactory(number=921, street_address="12 Oak Court")
    lane = LotFactory(number=922, street_address="12 Oak Lane")
    assert assistant_board.homes_named(board, "What does 12 Oak Court have open?") == [court]
    assert assistant_board.homes_named(board, "what does 12 oak lane owe") == [lane]
    assert assistant_board.homes_named(board, "what does 12 Oak Ln owe") == [lane]
    assert len(assistant_board.homes_named(board, "what does 12 oak owe")) == 2
    assert assistant_board.homes_named(board, "who owns 12 oak drive") == []
    assert assistant_board.homes_named(board, "who owns house 12 oak drive") == []
    hill = LotFactory(number=923, street_address="14 Oak Hill Court")
    LotFactory(number=924, street_address="14 Oak Tree Court")
    assert assistant_board.homes_named(board, "what does 14 oak hill ct owe") == [hill]


def test_an_address_on_record_with_its_town_is_found(board):
    town = LotFactory(number=925, street_address="3 Gamma Way, Anytown, PA 19000")
    for words in ("what does 3 Gamma Way owe", "who owns house 3 on gamma way"):
        assert assistant_board.homes_named(board, words) == [town]


def test_every_number_after_property_goes():
    for words in (
        "properties 12 and 13",
        "properties 12, 13, and 14",
        "property 12-14",
        "property12",
        "property: 12",
        "Property No. 12",
    ):
        assert not set("1234") & set(assistant.scrub(f"What does {words} owe?"))


def test_a_committee_members_events_stay_out_of_a_request(owner):
    import dataclasses

    roles = dataclasses.replace(
        assistant_mine.policy.roles_for(owner), committee_ids=frozenset({1})
    )
    with mock.patch("core.policy.roles_for", return_value=roles):
        assert assistant_mine._has_two_sides(owner)


def test_a_home_with_no_owner_says_so(board):
    LotFactory(number=931, street_address="7 Elm Court")
    text = _text(_get("home", board, "lot 931"))
    assert "current owners" not in text and "No owner" in text


def test_what_an_earlier_account_owes_is_said_beside_the_current_owners(board, lot, owner):
    from community import services

    _charge(lot, 30000, days=40)
    buyer = make_member()
    services.transfer_lot(
        lot, new_owners=[buyer.person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    text = _text(_get("home", board, "lot 912"))
    assert "current owners owe nothing" in text
    assert "$300.00 is still owed on an earlier account" in text


def test_the_inspection_due_first_comes_first_and_an_overdue_one_says_so(board):
    from operations import inspections

    today = timezone.localdate()
    plans = [SimpleNamespace(pk=n, title=f"Plan {n}") for n in range(1, 8)]
    days = {1: 40, 2: 30, 3: None, 4: 20, 5: 0, 6: 10, 7: -5}

    def next_round(plan, _today=None):
        return None if days[plan.pk] is None else today + datetime.timedelta(days=days[plan.pk])

    with (
        mock.patch.object(inspections, "plans_for") as rows,
        mock.patch.object(inspections, "due_list", return_value=[]),
        mock.patch.object(inspections, "last_filed", return_value=None),
        mock.patch.object(inspections, "next_round", next_round),
    ):
        rows.return_value.filter.return_value.order_by.return_value = plans
        got = _get("inspections", board)
    assert got.lines[0].text.startswith("Plan 7: overdue since")
    assert got.lines[1].text.startswith("Plan 5: due today")
    assert "Plan 3" not in _text(got) and "2 more" in _text(got)


def test_a_canceled_refund_is_never_said_to_have_been_paid(owner, lot):
    from ledger.models import LedgerEntry

    day = timezone.localdate()
    paid = ledger.record_payment(lot=lot, amount_cents=9000, received_on=day, actor=SYSTEM)
    refund = LedgerEntry.objects.create(
        lot=lot,
        account_id=paid.account_id,
        kind="refund",
        amount_cents=5000,
        description="Refund",
        posted_on=day,
    )
    assert "$50.00 was refunded" in _text(_get("my_payments", owner))
    ledger.reverse_entry(refund, reason="Check voided", actor=SYSTEM)
    text = _text(_get("my_payments", owner))
    assert "was refunded" not in text and "$50.00 refund of" in text and "was canceled" in text


def test_with_two_homes_each_notice_names_its_home(lot):
    second = LotFactory(number=914, street_address="9 Birch Lane")
    owner = make_member(lots=[lot, second])
    assert "for your homes" in _text(_get("my_violations", owner))
    _violation(second)
    assert _get("my_violations", owner).lines[0].text.startswith("9 Birch Lane: ")


def test_a_first_payment_on_its_way_isnt_called_missing(owner, lot):
    row = {"base_cents": 4200, "started": timezone.now()}
    with mock.patch("payments.bank_status.processing", return_value=[row]):
        assert "don't see a payment" not in _text(_get("my_payments", owner))


def test_an_announcement_that_ended_is_left_out(owner):
    from comms.models import Announcement

    Announcement.objects.create(
        title="Water off Tuesday",
        body="b",
        published_by=make_member(board=True),
        expires_at=timezone.now() - datetime.timedelta(hours=1),
    )
    assert "Water off" not in _text(_get("announcements", owner))


def test_switching_modes_is_offered_only_for_an_answer_that_waits_there(board, lot):
    request = _request(board, "home")
    assert "Board Mode" in assistant_mine.board_first(board, "past_due", request).lines[0].text
    features.set_feature("inspections", False, actor=SYSTEM)
    assert assistant_mine.board_first(board, "inspections", request) is None
    assert assistant_mine.board_first(board, "waiting", request) is None


def test_a_carried_conversation_knows_every_page_an_answer_reads():
    """Turn a page off and the cards that show it go too."""
    import inspect
    import re

    from community import assistant_lookups

    used = set()
    for module in (assistant_board, assistant_lookups):
        source = inspect.getsource(module)
        used |= set(re.findall(r"\bon\(\s*\"(\w+)\"", source))
        used |= set(re.findall(r"_link\(\"[^\"]+\", \"(\w+)\"", source))
        used |= set(re.findall(r"part\(\s*\"(\w+)\"", source))
    assert len(used) > 12
    assert {features.BY_URL.get(u) for u in used} - {None} <= {
        features.BY_URL.get(p) for p in assistant_mine.PAGES
    }


def test_a_question_about_one_home_is_no_gap_in_the_guide():
    from community import community_guide

    for question in ("What does lot 12 have open?", "What does 165 Orchard Way owe?"):
        kept = community_guide._REMOVED_HOME.sub("lot 1", assistant.scrub(question))
        assert assistant_mine.quick_intent(kept) == "home"


def test_past_due_reads_no_more_for_each_home(board):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def reads():
        with CaptureQueriesContext(
            connection,
        ) as seen:
            _get("past_due", board)
        return len(seen)

    lots = [LotFactory(number=940 + n) for n in range(10)]
    for lot in lots[:2]:
        make_member(lots=[lot])
        _charge(lot, days=70)
    few = reads()
    for lot in lots[2:]:
        make_member(lots=[lot])
        _charge(lot, days=70)
    assert reads() - few <= 8 * 6, "a home's own reads only, never the settings again"


# --- The FAQ ---


def test_the_faq_is_in_the_library_while_its_page_is_on(on):
    from comms.models import FaqEntry
    from community.models import AssistantPassage

    by = make_member(board=True)
    FaqEntry.objects.create(question="When is trash day?", answer="On Tuesdays.", updated_by=by)
    FaqEntry.objects.create(
        question="A hidden draft?", answer="Not yet.", published=False, updated_by=by
    )
    assistant.ensure_library()
    rows = AssistantPassage.objects.filter(kind="faq")
    assert [r.label for r in rows] == ["FAQ: When is trash day?"]
    assert "hidden" not in " ".join(r.text for r in rows)
    features.set_feature("faq", False, actor=SYSTEM)
    assistant.ensure_library()
    assert not AssistantPassage.objects.filter(kind="faq").exists()


def test_a_faq_source_opens_its_own_answer(client):
    from comms.models import FaqEntry

    user = make_member(lots=[LotFactory()])
    FaqEntry.objects.create(
        question="When is trash day?", answer="On Tuesdays.", updated_by=make_member(board=True)
    )
    client.force_login(user)
    (passage,) = assistant._faq_passages()
    page = client.get(passage["url"], follow=True).content.decode()
    assert "On Tuesdays." in page
