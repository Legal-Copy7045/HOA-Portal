"""Nothing due through the portal before its first charge (G3, go-live plan,
owner 2026-12-21: owners "create their accounts and setup their payments,
but nothing be done until the first assessment is posted in April";
ledger/go_live.py, rule ``golive.first_charge_on``)."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from community import pa_law
from community import services as community
from community.rules import REGISTRY
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import autopost, go_live, services
from ledger import tasks as ledger_tasks
from ledger.models import AssessmentPostingCheck, LedgerEntry

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 2, 10)
FIRST = datetime.date(2027, 4, 1)
CITE = "Board resolution 2027-02 (test)"


def _rule(key, value):
    community.set_rule(key=key, value=value, citation=CITE, actor=SYSTEM)


@pytest.fixture
def w():
    board = make_member(board=True)
    lot = LotFactory(street_address="1 Alpha Way")
    owner = make_member(lots=[lot], since=datetime.date(2025, 1, 1))
    _rule("dues.monthly_cents", "4000")
    _rule("golive.first_charge_on", FIRST.isoformat())
    return {"board": board, "lot": lot, "owner": owner}


def test_the_rule_is_cited_optional_and_has_a_guide():
    spec = REGISTRY["golive.first_charge_on"]
    assert spec.citation_required and spec.optional and spec.cited
    assert pa_law.guide("golive.first_charge_on") is not None


def test_no_rule_means_no_first_charge_mode():
    assert go_live.first_charge_on() is None
    assert go_live.before_first_charge() is None
    assert go_live.nothing_due_words() == ""


def test_before_the_day_the_portal_takes_no_money(w):
    assert go_live.before_first_charge() == FIRST
    assert go_live.before_first_charge(FIRST) is None
    assert "April 1, 2027" in go_live.nothing_due_words()
    assert "April 1, 2027" in go_live.autopay_words()


def test_an_earlier_month_is_never_posted(w):
    with pytest.raises(services.LedgerError, match="April 2027"):
        services.post_monthly_assessments(year=2027, month=3, actor=w["board"])
    assert not LedgerEntry.objects.unscoped("t").filter(kind="assessment").exists()


def test_the_first_month_posts(w):
    assert services.post_monthly_assessments(year=2027, month=4, actor=w["board"]) == 1


def test_automatic_posting_skips_earlier_months_quietly(w):
    _rule("dues.auto_post", "true")
    assert ledger_tasks.monthly_assessments(timestamp=0) == 0
    assert not AssessmentPostingCheck.objects.filter(failed_at__isnull=False).exists()
    assert autopost.missed() is None


def test_no_one_time_payment_or_prepayment_is_taken(w):
    from payments import checkout

    with pytest.raises(checkout.PaymentError, match="Nothing is due here yet"):
        checkout.quote(w["owner"], w["lot"], amount_cents=4000)


def test_an_open_charge_is_not_taken_either(w):
    # Release stand-in SIR-002: nothing at all is paid here before the day.
    from payments import checkout

    services.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=2500,
        description="A charge (test)",
        actor=SYSTEM,
    )
    with pytest.raises(checkout.PaymentError, match="Nothing is due here yet"):
        checkout.quote(w["owner"], w["lot"])


def test_a_pay_code_asks_for_nothing_before_the_day(w):
    from payments import pay_codes

    class Row:
        lot_id = w["lot"].pk

    assert pay_codes.amount_due(Row()) == (0, [])


def test_upcoming_charges_start_with_the_first_charge_month(w):
    rows = services.upcoming_charges(-8000, lot_id=w["lot"].pk, months=3)
    assert (rows[0].due_on.year, rows[0].due_on.month) == (2027, 4)
    # The credit is used from April, not by the months before it.
    assert rows[0].covered_by_credit


def test_my_account_says_nothing_is_due_and_drops_the_check_address(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="first-charge-line"' in page
    assert "April 1, 2027" in page
    assert 'data-testid="pay-by-check"' not in page
    assert 'data-testid="pay-online-first"' not in page  # SIR-603


def test_the_dashboard_tells_owners_to_keep_paying_as_today(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="first-charge-banner"' in page
    assert "beginning with the April 2027 payment" in page
    assert "Pay earlier months the way you do today." in page


def test_a_mid_month_first_charge_day_names_the_month_the_portal_collects(w):
    # Release 0.155 stand-in SIR-801: with dues due on the 1st and the first
    # charge on the 15th, the portal collects April itself, so owners are told
    # April is the first payment here and only earlier months go the old way.
    _rule("golive.first_charge_on", "2027-04-15")
    banner = go_live.owner_banner(w["owner"])
    assert "beginning with the April 2027 payment" in banner
    assert "through April 14" not in banner
    assert "the April 2027 payment, due April 15, 2027" in go_live.nothing_due_words()
    assert "for April 2027" in go_live.autopay_words()


def test_a_board_member_who_owns_no_home_sees_no_owner_banner(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="first-charge-banner"' not in page


def test_the_banner_never_names_the_payment_supplier(w):
    words = go_live.owner_banner(w["owner"]) + go_live.nothing_due_words()
    assert "Stripe" not in words and "stripe" not in words.lower()


def test_the_wizard_paying_step_gives_the_first_payment_day(w):
    from community.owner_setup_views import _first_charge_words

    assert "First automatic payment: April 1, 2027" in _first_charge_words()


def test_without_automatic_payments_the_wizard_says_nothing_is_due(w):
    from community.owner_setup_views import _first_charge_words

    words = _first_charge_words(autopay=False)
    assert "Nothing is due here yet" in words and "automatic" not in words


def test_the_dues_posting_card_never_defaults_to_an_earlier_month(client, w):
    client.force_login(w["board"])
    response = client.get(reverse("ledger_home"))
    assert response.context["default_period"] >= "2027-04"


def test_on_the_day_everything_is_normal(w):
    import time_machine

    with time_machine.travel(datetime.datetime(2027, 4, 1, 17, 0), tick=False):
        assert go_live.before_first_charge() is None
        assert go_live.owner_banner(w["owner"]) == ""


def test_make_a_payment_offers_no_one_time_pay_before_the_day(rf, w):
    # Release 0.155 stand-in SIR-506: checkout would refuse every amount.
    from payments import hub

    request = rf.get("/")
    request.user = w["owner"]
    panel = hub.panel(request, w["lot"], option=hub.PAY)
    assert hub.PAY not in [b["option"] for b in panel["buttons"]]
    assert panel["option"] == "" and "quote" not in panel
    assert "Nothing is due here yet" in panel["first_charge_words"]


def test_the_pay_code_page_gives_the_first_payment_day_before_it(w):
    # Release 0.155 stand-in SIR-505: never "nothing is due, thank you".
    from payments import guest_views

    assert "April 1, 2027" in guest_views._first_charge_words()
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "templates/payments/guest/pay.html").read_text()
    assert 'data-testid="guest-first-charge"' in page


def test_dues_due_after_the_first_charge_day_name_the_due_day(w):
    """#452: the first charge on the 1st with dues due on the 10th is paid on the 10th."""
    _rule("golive.first_charge_on", "2027-04-01")
    _rule("dues.due_day", "10")
    assert "due April 10, 2027" in go_live.nothing_due_words()
    assert "First automatic payment: April 10, 2027" in go_live.autopay_words()


def test_the_dues_posting_card_offers_no_month_before_the_first_charge(client, w):
    from django.utils import timezone

    today = timezone.localdate()
    first = today.replace(day=1)
    _rule("golive.first_charge_on", first.isoformat())
    client.force_login(w["board"])
    options = client.get(reverse("ledger_home")).context["month_options"]
    assert options and min(m["value"] for m in options) == f"{first:%Y-%m}"


def test_no_pay_button_leads_to_a_page_that_takes_nothing(client, w, monkeypatch):
    """#440 SIR-951: the dashboard, My items, the phone bar's Pay, the set-up steps
    and the statement email offer no one-time payment before the first charge."""
    from community import help_views
    from community.models import Account
    from core import my_items
    from core.scoping import system_access
    from ledger import statement_email

    monkeypatch.setattr("payments.services.online_payments_enabled", lambda request=None: True)
    services.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=2500,
        description="A charge (test)",
        actor=SYSTEM,
    )
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"])

    def offered():
        owed = next(i for i in my_items.items_for(w["owner"]) if i.kind == "owe")
        return owed, help_views._payments_extra(w["owner"], None)[0]

    owed, extra = offered()
    assert owed.pay_url == "" and owed.action_url == reverse("my_account")
    assert "until April 1, 2027" in owed.pay_note
    assert extra["pay"] == "" and extra["monthly"]
    assert statement_email._pay_url(account, 1000) == ""
    client.force_login(w["owner"])
    assert 'data-testid="owner-pay-now"' not in client.get(reverse("home")).content.decode()
    # From the day on, all of them are back.
    monkeypatch.setattr(go_live, "before_first_charge", lambda on=None: None)
    owed, extra = offered()
    assert owed.pay_url and extra["pay"] and statement_email._pay_url(account, 1000)


def test_emails_and_letters_name_the_day_paying_online_starts(w, monkeypatch):
    """0.161 review SIR-3501 to SIR-3503: they offered a payment the portal refused."""
    from comms import paper_statements
    from ledger import statement_email, statement_send
    from payments.services import email_pay_lines

    monkeypatch.setattr("payments.services.online_payments_enabled", lambda request=None: True)
    plan = SimpleNamespace(lot=w["lot"], period="", period_label="as of today")

    def words():
        return (
            "\n".join(email_pay_lines(pay_link="https://portal.example/account/")),
            statement_send._letter_words(plan)[1],
            paper_statements.body(),
        )

    for text in words():
        assert "April 1, 2027" in text and "quickest way" not in text
    assert "pay online" not in statement_email.no_login_lines()[0]
    monkeypatch.setattr(go_live, "before_first_charge", lambda on=None: None)
    for text in words():
        assert "The quickest way to pay is online" in text and "2027" not in text
    assert "pay online" in statement_email.no_login_lines()[0]


def test_the_posting_card_says_when_the_first_charge_is_months_ahead(client, w, monkeypatch):
    """0.161 review SIR-3505: it said no monthly amount was set."""
    from django.utils import timezone

    first = (timezone.localdate() + datetime.timedelta(days=200)).replace(day=1)
    _rule("golive.first_charge_on", first.isoformat())
    client.force_login(w["board"])
    page = client.get(reverse("ledger_home")).content.decode()
    assert 'data-testid="first-charge-later"' in page and f"{first:%B %Y}" in page
    assert "amount is set. Set it in" not in page
    # No amount recorded: the card says that instead (SIR-507).
    monkeypatch.setattr(services, "dues_amount_for_period", lambda *a, **kw: 0)
    page = client.get(reverse("ledger_home")).content.decode()
    assert 'data-testid="first-charge-later"' not in page and "amount is set. Set it in" in page


def test_a_carried_over_balance_is_held_until_the_first_charge(w):
    """Catch-up #440 (BUG-003): no reminder, notice, late fee or interest asks for money the
    portal can't take yet; on the first charge day the normal rules begin."""
    from ledger import accounting, collection_policy

    day = datetime.date(2026, 11, 30)
    services.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=12_000,
        description="Opening balance carried over",
        posted_on=day,
        actor=SYSTEM,
        reference="opening:1",
    )
    assert go_live.held_before() == FIRST and go_live.is_held(day)
    assert go_live.past_due_not_held(w["lot"].pk) == 0
    assert "takes no payments until April 1, 2027" in go_live.notice_words(w["lot"].pk)
    t = collection_policy.timeline(w["lot"])
    assert t.paused and "April 1, 2027" in t.status
    assert accounting.send_courtesy_reminders() == 0
    assert go_live.held_before(FIRST) is None
    assert go_live.past_due_not_held(w["lot"].pk, FIRST) == 12_000


def test_paper_and_help_say_the_day_online_payment_starts(w, monkeypatch):
    """Catch-up #468 (SIR-504): before the first portal charge nothing invites an owner to
    pay online now; from that day on the words are the usual ones."""
    from comms import paper_statements
    from community import help as owner_help
    from community import welcome_letter
    from ledger import payment_slips, statement_send
    from payments.services import email_pay_lines

    monkeypatch.setattr("payments.services.online_payments_enabled", lambda *a, **kw: True)
    plan = SimpleNamespace(lot=w["lot"], period_label="for February 2027", period="2027-02")

    def texts():
        slips = " ".join(str(x) for x in payment_slips._paragraphs(w["lot"], 2027))
        ways = str([vars(s) for s in owner_help._switching()])
        letter = statement_send._letter_words(plan)[1]
        email = " ".join(email_pay_lines(pay_link="https://portal.example/", online=True))
        return slips, ways, welcome_letter.how_to_pay(), letter, paper_statements.body(), email

    for text in texts():
        assert "from April 1, 2027" in text
    _rule("golive.first_charge_on", datetime.date(2026, 1, 1).isoformat())
    for text in texts():
        assert "from January" not in text and "from April" not in text


def test_a_charge_held_only_for_the_first_portal_charge_says_that_day(w):
    """Stand-in SIR-4503: with a grace period for the opening balances alone, a charge made
    inside it is let go on the first portal charge day, not at the period's end."""
    _rule("golive.grace_start", "2027-03-01")
    _rule("golive.grace_end", "2027-05-31")
    on = datetime.date(2027, 3, 20)
    opening, later = datetime.date(2027, 2, 1), datetime.date(2027, 3, 15)
    assert go_live.is_held(opening, on) and go_live.is_held(later, on)
    assert go_live.paused_words(on, opening).endswith("May 31, 2027")
    assert go_live.paused_words(on, later).endswith("takes no payments until April 1, 2027")
    assert not go_live.is_held(later, FIRST) and go_live.is_held(opening, FIRST)
    # The same before the period has begun: it takes over from the first charge day.
    before = datetime.date(2027, 2, 15)
    assert go_live.paused_words(before, opening).endswith("May 31, 2027")


def test_a_former_owners_balance_is_held_too(w):
    """Stand-in SIR-4505: no notice asks a seller for money the portal can't take yet."""
    from community.models import Account
    from core.scoping import system_access
    from ledger import former_owners

    services.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=30_000,
        description="Opening balance carried over",
        posted_on=datetime.date(2026, 11, 30),
        actor=SYSTEM,
        reference="opening:1",
    )
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"])
        buyer = make_member().person
    community.transfer_lot(
        w["lot"], new_owners=[buyer], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    account.refresh_from_db()
    s = former_owners.standing(account)
    assert s.past_due_cents == 30_000 and s.next_key == "" and not s.due
    assert "takes no payments until April 1, 2027" in s.status
    # From the day on, the policy's steps are offered.
    assert "takes no payments" not in former_owners.standing(account, FIRST).status


def test_no_late_fee_for_a_charge_that_fell_late_before_the_portal_took_payments(w):
    """Stand-in SIR-5951: the fee was due on the very first day it could be paid."""
    march, april = datetime.date(2027, 3, 1), datetime.date(2027, 4, 17)
    assert go_live.late_fee_waived(march, datetime.date(2027, 3, 17), FIRST)
    assert go_live.late_fee_waived(march, FIRST, april)
    assert not go_live.late_fee_waived(march, FIRST + datetime.timedelta(days=1), april)
    assert not go_live.late_fee_waived(FIRST, april, april)


def test_a_former_owners_notice_asks_only_for_what_is_not_held(w, monkeypatch):
    """Stand-in SIR-5952: the letter demanded the held opening balance too."""
    from community.models import Account
    from core.scoping import system_access
    from ledger import former_owners

    with system_access("t"):
        account = Account.objects.get(lot=w["lot"])
    today = timezone.localdate()
    held, asked = today - datetime.timedelta(days=60), today - datetime.timedelta(days=40)
    for on, cents in ((held, 30_000), (asked, 5_000)):
        services.post_charge(
            lot=w["lot"],
            kind="other_charge",
            amount_cents=cents,
            description="A charge",
            posted_on=on,
            actor=SYSTEM,
            reference=f"held-test:{cents}",
        )
    monkeypatch.setattr(go_live, "is_held", lambda on, _today=None: on == held)
    s = former_owners.standing(account)
    assert s.past_due_cents == 35_000 and s.asked_cents == 5_000
    assert s.days_past_due == 60 and s.asked_days == 40  # the to-do's days (0.166 review)
    _subject, body, _certified = former_owners.notice_words(s, former_owners.NOTICES[0])
    assert "$50.00" in body and "$350.00" not in body


@pytest.mark.parametrize(
    ("first", "on", "due"),
    [
        (datetime.date(2027, 4, 15), datetime.date(2027, 2, 10), datetime.date(2027, 4, 15)),
        (datetime.date(2027, 4, 15), datetime.date(2027, 4, 5), datetime.date(2027, 4, 15)),
        (datetime.date(2027, 4, 1), datetime.date(2027, 2, 10), datetime.date(2027, 4, 1)),
    ],
)
def test_the_first_upcoming_charge_is_never_before_the_first_charge_day(w, first, on, due):
    """Catch-up #426 (SIR-608): the list said the 1st while the banner said the 15th."""
    _rule("golive.first_charge_on", first.isoformat())
    rows = services.upcoming_charges(0, lot_id=w["lot"].pk, on=on)
    assert [r.due_on for r in rows] == [
        due,
        datetime.date(2027, 5, 1),
        datetime.date(2027, 6, 1),
    ]
    assert rows[0].due_on == go_live.first_payment_on(first)
