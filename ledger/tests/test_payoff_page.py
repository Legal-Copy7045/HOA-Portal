"""The payoff page (D-PAYOFF, owner 2026-12-25): it goes out with a resale
certificate, or by itself (68 Pa.C.S. § 5315(h)); one total with everything that
comes due by its good-through date, where to send the money, and the closing's
check recorded from it. Fictional data only."""

from __future__ import annotations

import datetime
import io

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from community import services as community
from community.models import CommunityProfile
from community.tests.factories import LotFactory, days_ago, make_member
from core.dates import add_business_days
from core.policy import SYSTEM
from core.workflow import WorkflowError
from ledger import collection_holds, payoff, resale, services
from ledger.models import EntryKind, LedgerEntry, ResaleRequest
from ledger.tests.test_resale_issue import (  # noqa: F401  (fixtures)
    _issue,
    _pages,
    _rules_before_0870,
    _stored,
    ready,
    w,
)

pytestmark = pytest.mark.django_db
CITE = "Declaration §1.1 (test)"
REMIT = "Example Management Co. (test)\n1 Example Road\nExampletown, PA 00000"


def _rule(**values):
    for key, value in values.items():
        community.set_rule(key=key.replace("__", "."), value=value, citation=CITE, actor=SYSTEM)


@pytest.fixture
def home(w):  # noqa: F811
    """Dues of $45 due on the 1st, a mailing address and the signing provision."""
    _rule(resale__cert__officer_authority="Bylaws Article V (test)")
    profile = CommunityProfile.get()
    profile.remit_to = REMIT
    profile.letter_contact = "the office at 555-0100"
    profile.save()
    return w


@pytest.fixture
def mid_month(monkeypatch):
    """The 10th, so exactly one monthly assessment comes due in 30 days."""
    today = datetime.date(2027, 5, 10)
    real = timezone.localdate
    monkeypatch.setattr(
        timezone, "localdate", lambda value=None, *a, **k: real(value) if value else today
    )
    return today


def _ask(home, purpose="payoff", who="owner", **kw):
    if purpose == "payoff_sale":  # only for a sale whose certificate was issued
        from ledger.accounts import current_account_id

        ResaleRequest.objects.create(
            lot=home["lot"],
            account_id=current_account_id(home["lot"].pk),
            requested_by=home["owner"],
            requester_name="Pat (test)",
            state="issued",
        )
    return services.request_resale(
        lot=home["lot"], requester_name="Pat (test)", purpose=purpose, actor=home[who], **kw
    )


def _charge(home, cents, on, kind=EntryKind.ASSESSMENT, period="", **kw):
    from ledger.accounts import current_account_id

    return LedgerEntry.objects.create(
        lot=home["lot"],
        account_id=current_account_id(home["lot"].pk),
        kind=kind,
        amount_cents=cents,
        posted_on=on,
        period=period,
        description="test",
        **kw,
    )


# --- The figure ---------------------------------------------------------------------------


def test_the_total_is_today_plus_what_comes_due_by_the_good_through_date(home, mid_month):
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    p = payoff.figures(_ask(home), mid_month)
    assert p.good_through == datetime.date(2027, 6, 9)
    assert p.balance_cents == 4500
    assert [(d, c) for _t, d, c in p.coming] == [(datetime.date(2027, 6, 1), 4500)]
    assert p.added == [] and p.fee_cents == 0 and p.contribution_cents == 0
    assert p.total_cents == 9000


def test_a_sale_adds_the_certificate_fee_and_the_buyers_contribution(home, mid_month):
    _rule(resale__fee_cents="10000", resale__capital_contribution_cents="20000")
    sale = _ask(home, "sale")
    p = payoff.figures(sale, mid_month)
    assert (p.fee_cents, p.contribution_cents) == (10000, 20000)
    assert p.total_cents == 4500 + 10000 + 20000
    # A corrected certificate's fee is on the account already.
    assert payoff.figures(sale, mid_month, correcting=True).fee_cents == 0
    # The page by itself has no fee; only one for a sale states the contribution.
    assert payoff.figures(_ask(home, "payoff_sale"), mid_month).total_cents == 4500 + 20000
    assert payoff.figures(_ask(home, "payoff"), mid_month).total_cents == 4500


def test_a_credit_pays_what_comes_due_but_never_the_buyers_contribution(home, mid_month):
    _rule(resale__capital_contribution_cents="20000")
    _charge(home, -10000, datetime.date(2027, 5, 2), kind=EntryKind.PAYMENT)
    p = payoff.figures(_ask(home, "payoff_sale"), mid_month)
    assert p.credit_left_cents == 5500
    assert p.total_cents == 20000


@pytest.mark.parametrize(
    ("closing", "days"),
    [(None, 30), (-5, 30), (12, 30), (45, 45), (60, 60), (61, 30)],
)
def test_good_for_thirty_days_or_a_known_closing_up_to_sixty(closing, days):
    today = datetime.date(2027, 5, 10)
    on = today + datetime.timedelta(days=closing) if closing is not None else None
    assert payoff.good_through(on, today) == today + datetime.timedelta(days=days)


def test_interest_the_portal_will_post_is_in_it(home, mid_month, enable_feature_interest):
    _rule(interest__annual_rate_bp="1200", interest__grace_days="10", interest__posting_day="15")
    _charge(home, 100000, datetime.date(2027, 4, 1), period="2027-04")
    p = payoff.figures(_ask(home), mid_month)
    # One month at 1% on $1,000 and on May's dues, not posted yet but past the grace days,
    # posted May 15; June's is after the good-through date.
    assert [(d, c) for _t, d, c in p.added] == [(datetime.date(2027, 5, 15), 1045)]
    assert p.total_cents == 100000 + 1045 + 4500 + 4500


def test_interest_already_posted_this_month_is_not_counted_twice(
    home, mid_month, enable_feature_interest
):
    _rule(interest__annual_rate_bp="1200", interest__grace_days="10", interest__posting_day="5")
    _charge(home, 100000, datetime.date(2027, 4, 1), period="2027-04")
    _charge(home, 1000, datetime.date(2027, 5, 5), kind=EntryKind.INTEREST, period="2027-05")
    p = payoff.figures(_ask(home), mid_month)
    assert [d for _t, d, _c in p.added] == [datetime.date(2027, 6, 5)]


@pytest.fixture
def enable_feature_interest(monkeypatch):
    from core import features

    real = features.enabled
    monkeypatch.setattr(
        features, "enabled", lambda key, *a, **k: key == "overdue_interest" or real(key, *a, **k)
    )


def _automatic_late_fees(home):
    from operations.standing_specs import LATE_FEES
    from operations.tests.standing_helpers import turn_on

    limits = {"fee_cents": 5000, "homes": 20, "bank_days": 3}
    turn_on(LATE_FEES, by=home["treasurer"], second=make_member(board=True), limits=limits)


def test_a_late_fee_that_falls_due_the_next_month_is_in_it(home, mid_month, settings):
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents="2500", late_fee__grace_days="30")
    _automatic_late_fees(home)
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    p = payoff.figures(_ask(home), mid_month)
    assert p.added == [("Late fee", datetime.date(2027, 6, 1), 2500)]


def test_no_late_fee_when_only_an_older_fee_kept_the_month_open(home, mid_month, settings):
    """The daily job charges none (D-LAW-ORDER), so the total asks for none either."""
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents="2500", late_fee__grace_days="15")
    _automatic_late_fees(home)
    _charge(home, 2500, datetime.date(2027, 4, 20), kind=EntryKind.LATE_FEE, period="2027-04")
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    services.record_payment(
        lot=home["lot"],
        amount_cents=4500,
        received_on=datetime.date(2027, 5, 3),
        method="check",
        reference="101",
        actor=home["treasurer"],
    )
    p = payoff.figures(_ask(home), mid_month)
    assert p.balance_cents == 2500
    assert p.added == []


@pytest.mark.parametrize("held", [True, False])
def test_no_late_fee_for_a_month_that_fell_late_on_hold(home, mid_month, settings, held):
    """The daily job charges none after the hold ends (D-LATE-FEE-AUTO)."""
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents="2500", late_fee__grace_days="15")
    _automatic_late_fees(home)
    _charge(home, 4500, datetime.date(2027, 4, 20), period="2027-04")
    if held:  # on the day the month fell late
        noon = datetime.datetime(2027, 5, 6, 12, tzinfo=timezone.get_default_timezone())
        with time_machine.travel(noon):
            collection_holds.place(home["lot"], reason="other", note="x", actor=home["treasurer"])
            collection_holds.lift(home["lot"], note="x", actor=home["treasurer"])
    p = payoff.figures(_ask(home), mid_month)
    may = ("Late fee", datetime.date(2027, 5, 26), 2500)  # May's own, not posted yet
    assert p.added == ([may] if held else [("Late fee", mid_month, 2500), may])


def test_a_month_posted_late_falls_late_later(home, mid_month, settings):
    """As the daily job, the grace days count from the day it was posted."""
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents="2500", late_fee__grace_days="15")
    _automatic_late_fees(home)
    posted = datetime.datetime(2027, 5, 8, 16, tzinfo=datetime.UTC)
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05", created_at=posted)
    p = payoff.figures(_ask(home), mid_month)
    assert p.added == [("Late fee", datetime.date(2027, 5, 24), 2500)]


@pytest.mark.parametrize("automatic", [True, False])
def test_late_fees_only_when_the_portal_posts_them_by_itself(home, mid_month, settings, automatic):
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(
        late_fee__cents="2500",
        late_fee__grace_days="15",
    )
    if automatic:
        _automatic_late_fees(home)
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    p = payoff.figures(_ask(home), mid_month)
    # May's falls late on May 17; June's (June 17) is after the good-through date.
    expected = [("Late fee", datetime.date(2027, 5, 17), 2500)] if automatic else []
    assert p.added == expected


# --- The page ------------------------------------------------------------------------------


def test_the_certificate_keeps_its_wording_and_the_payoff_page_follows_it(ready):  # noqa: F811
    pages = _pages(services.resale_certificate(ready["obj"]))
    at = next(i for i, t in enumerate(pages) if "PAYOFF STATEMENT" in t)
    assert "It is not a payoff statement. The payoff page after it" in pages[at - 1]
    assert "Attachment A" in pages[at + 1]
    page = pages[at]
    assert "Total to pay at closing" in page and "Good through" in page
    assert "68 Pa.C.S. § 5315(h)" in page
    assert ready["obj"].number_label in page


def test_the_page_by_itself_is_one_signed_page_with_where_to_pay(home):
    obj = _ask(home, "payoff")
    _issue(obj, home["treasurer"])
    pages = _pages(_stored(obj))
    assert len(pages) == 1
    text = pages[0]
    assert "Signed electronically on" in text and "Treasurer" in text
    assert "1 Example Road, Exampletown, PA 00000" in text
    assert "the office at 555-0100" in text
    assert "HOMEOWNER ASSOCIATION RESALE CERTIFICATE" not in text
    assert "After closing" not in text  # a refinance: nobody moves
    assert "stripe" not in text.lower()
    revision = services.certificate_revisions(obj)[0]
    assert revision.payoff_cents is not None
    assert revision.good_through == timezone.localdate() + datetime.timedelta(days=30)


def test_due_in_ten_business_days_with_no_fee(home):
    _rule(resale__fee_cents="10000", resale__deadline_days="10")
    obj = _ask(home)
    assert obj.due_on == add_business_days(timezone.localdate(), 10)
    assert obj.fee_cents is None
    _issue(obj, home["treasurer"])
    assert not LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.RESALE_FEE).exists()


def test_it_needs_only_a_mailing_address_and_a_signer(home):
    obj = _ask(home)
    assert resale.issue_problems(obj, home["treasurer"]) == []
    CommunityProfile.objects.update(remit_to="")
    CommunityProfile.get().refresh_from_db()
    problems = resale.issue_problems(obj, home["treasurer"])
    assert len(problems) == 1 and "mailing address" in str(problems[0])


def test_a_payoff_page_is_never_the_next_certificates_starting_point(ready):  # noqa: F811
    first = _ask(ready, "payoff")
    CommunityProfile.objects.update(remit_to=REMIT)
    _issue(first, ready["treasurer"])
    _values, source = resale.prefill(ready["obj"])
    assert first.number_label not in source


# --- Asking and issuing --------------------------------------------------------------------


def test_an_updated_page_needs_an_issued_certificate(home):
    with pytest.raises(services.LedgerError, match="its payoff page comes with it"):
        services.request_resale(
            lot=home["lot"], requester_name="Pat", purpose="payoff_sale", actor=home["owner"]
        )


def test_the_contribution_never_changes_before_the_good_through_date(home, mid_month, monkeypatch):
    from types import SimpleNamespace

    from ledger import capital_contribution

    # Two months of the monthly charge, which goes up on June 1.
    monkeypatch.setattr(
        capital_contribution,
        "terms",
        lambda on=None: SimpleNamespace(amount_cents=9000 if on.month == 5 else 10000),
    )
    p = payoff.figures(_ask(home, "payoff_sale"), mid_month)
    assert (p.contribution_cents, p.good_through) == (9000, datetime.date(2027, 5, 31))
    later = _ask(home, "payoff_sale", expected_settlement=datetime.date(2027, 6, 4))
    p = payoff.figures(later, mid_month)
    assert (p.contribution_cents, p.good_through) == (10000, datetime.date(2027, 6, 9))


@pytest.mark.parametrize("credit", [10000, 0])
def test_an_installment_never_uses_up_what_was_paid_ahead(home, mid_month, settings, credit):
    """Money paid ahead is for the dues first, as in the daily job (D-LAW-ORDER)."""
    from types import SimpleNamespace as Row

    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents="2500", late_fee__grace_days="1")
    _automatic_late_fees(home)
    due = datetime.date(2027, 6, 1)
    coming = [
        Row(kind="special", amount_cents=50000, due_on=due, description="Roof"),
        Row(kind="dues", amount_cents=4500, due_on=due, description="June"),
    ]
    from core.scoping import system_access
    from ledger.accounts import current_account_id

    if credit:
        _charge(home, -credit, datetime.date(2027, 5, 2), kind=EntryKind.PAYMENT)
    with system_access("t"):
        fees = payoff._late_fees(
            home["lot"].pk,
            current_account_id(home["lot"].pk),
            mid_month,
            datetime.date(2027, 6, 9),
            coming,
        )
    assert [c for _t, _d, c in fees] == ([] if credit else [2500])


@pytest.mark.parametrize("ahead", [9000, 8000])
def test_no_late_fee_for_a_month_to_come_short_only_by_a_raise(home, monkeypatch, settings, ahead):
    """#763 point 1: two months paid ahead at $45.00, June is $46.00; the daily job posts no
    fee, so the page lists none. Short by more than the raise, it does."""
    from ledger import dues
    from ledger.models_dues import RateSource

    today = datetime.date(2027, 5, 20)
    real = timezone.localdate
    monkeypatch.setattr(
        timezone, "localdate", lambda value=None, *a, **k: real(value) if value else today
    )
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents="2500", late_fee__grace_days="10")
    _automatic_late_fees(home)
    _charge(home, -ahead, datetime.date(2027, 4, 20), kind=EntryKind.PAYMENT)
    services.post_monthly_assessments(year=2027, month=5, actor=SYSTEM)
    dues._record(
        amount_cents=4600,
        effective_month=datetime.date(2027, 6, 1),
        source=RateSource.BUDGET,
        citation=CITE,
        actor=SYSTEM,
    )
    p = payoff.figures(_ask(home), today)
    assert [(d, c) for _t, d, c in p.coming] == [(datetime.date(2027, 6, 1), 4600)]
    fee = [] if ahead == 9000 else [("Late fee", datetime.date(2027, 6, 12), 2500)]
    assert p.added == fee
    assert p.total_cents == 4500 + 4600 - ahead + (0 if ahead == 9000 else 2500)


def test_the_board_gets_the_page_in_one_step(client, home, mailoutbox):
    client.force_login(home["treasurer"])
    client.post(
        reverse("resales"),
        {"lot": home["lot"].street_address, "requester_name": "T", "purpose": "payoff"},
    )
    obj = ResaleRequest.objects.unscoped("t").get()
    assert obj.state == "issued" and obj.issued_by == home["treasurer"]
    assert not [m for m in mailoutbox if "requested" in m.subject]  # nobody is asked to issue it
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert 'data-testid="payoff"' in page
    assert "certificate's answers" not in page and "Correct this certificate" not in page


def test_an_owner_asks_and_someone_else_issues_it(client, home):
    client.force_login(home["owner"])
    client.post(
        reverse("resales"),
        {"lot": home["lot"].pk, "requester_name": "Pat", "purpose": "payoff"},
    )
    obj = ResaleRequest.objects.unscoped("t").get()
    assert obj.state == "submitted"
    assert client.get(reverse("resale_pdf", args=[obj.pk])).status_code == 404
    with pytest.raises(Exception):  # noqa: B017  (policy or own matter)
        _issue(obj, home["owner"])
    steps = [t.label for t in services.resale_steps(obj, home["treasurer"])]
    assert steps == ["Issue payoff page", "Cancel"]
    from core.my_items import items_for

    mine = [i for i in items_for(home["treasurer"]) if f"Payoff page {obj.number_label}" in i.title]
    assert len(mine) == 1


def test_a_board_member_never_issues_their_own_homes_page(client, home):
    lot = LotFactory()
    member = make_member(board=True, lots=[lot])
    client.force_login(member)
    client.post(
        reverse("resales"),
        {"lot": lot.street_address, "requester_name": "Me", "purpose": "payoff"},
    )
    obj = ResaleRequest.objects.unscoped("t").get()
    assert obj.state == "submitted"


def test_another_owner_never_reaches_it(client, home):
    obj = _ask(home)
    _issue(obj, home["treasurer"])
    client.force_login(make_member(lots=[LotFactory()]))
    for name in ("resale_detail", "resale_pdf"):
        assert client.get(reverse(name, args=[obj.pk])).status_code == 404


def test_a_buyer_never_sees_the_sellers_page_and_it_ends_with_the_sale(client, home):
    obj = _ask(home)
    issued = _ask(home)
    _issue(issued, home["treasurer"])
    buyer = make_member()
    from community.models import Person
    from core.scoping import system_access

    with system_access("t"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=home["lot"], new_owners=[person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    client.force_login(buyer)
    assert client.get(reverse("resale_detail", args=[issued.pk])).status_code == 404
    with pytest.raises(WorkflowError, match="changed hands"):
        _issue(obj, home["treasurer"])


def test_an_updated_page_is_asked_for_instead_of_a_correction(home):
    obj = _ask(home)
    _issue(obj, home["treasurer"])
    obj.refresh_from_db()
    with pytest.raises(WorkflowError, match="updated payoff page"):
        services.RESALE.apply(obj, "correct", actor=home["treasurer"], note="x")


# --- The closing's check -------------------------------------------------------------------


def _pay(home, cents, reference, account=None, closing=None):
    return services.record_payment(
        lot=home["lot"],
        amount_cents=cents,
        received_on=timezone.localdate(),
        method="check",
        reference=reference,
        account_id=account,
        closing=closing,
        actor=home["treasurer"],
    )


def test_the_payment_form_is_filled_in_from_the_page(client, home):
    _rule(resale__capital_contribution_cents="20000")
    _charge(home, 123456, days_ago(1), period="2020-01")
    obj = _ask(home, "payoff_sale")
    _issue(obj, home["treasurer"])
    revision = services.certificate_revisions(obj)[0]
    client.force_login(home["treasurer"])
    detail = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    url = f"{reverse('lot_ledger', args=[home['lot'].pk])}?payoff={obj.pk}"
    assert url in detail
    response = client.get(url)
    sellers = revision.payoff_cents - 20000
    assert f'value="{sellers / 100:,.2f}"' in response.content.decode()
    # Recording it ties the payment to the page.
    client.post(
        reverse("lot_ledger_action", args=[home["lot"].pk, "payment"]),
        {
            "payoff": obj.pk,
            "amount_cents": "12.00",
            "received_on": timezone.localdate().isoformat(),
            "method": "check",
            "reference": "3001",
            "account_id": obj.account_id,
        },
    )
    obj.refresh_from_db()
    assert obj.closing_payment.reference == "3001"
    assert client.get(url.replace(f"payoff={obj.pk}", "payoff=\u00b2")).status_code == 200
    # Another home's page fills in nothing.
    other = client.get(f"{reverse('lot_ledger', args=[LotFactory().pk])}?payoff={obj.pk}")
    assert 'data-testid="closing-payment"' not in other.content.decode()


def test_a_closing_check_carries_no_check_fee_once_a_page_is_out(home):
    _rule(payments__accept_checks="yes", payments__check_fee_cents="500")
    _pay(home, 1000, "2001")
    fees = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.OTHER_CHARGE)
    assert fees.count() == 1  # an everyday check
    obj = _ask(home)
    _pay(home, 1000, "2002", closing=obj)
    assert fees.count() == 2  # no page is out yet
    _issue(obj, home["treasurer"])
    _pay(home, 1000, "2003", closing=obj)
    assert fees.count() == 2
    _pay(home, 1000, "2004")
    assert fees.count() == 3  # an everyday check while the page is out


@pytest.mark.parametrize("account_first", [True, False])
def test_one_closing_check_pays_the_seller_and_the_contribution(home, account_first):
    _rule(resale__capital_contribution_cents="20000")
    from community.models import Person
    from core.scoping import system_access
    from ledger.accounts import current_account_id

    seller = current_account_id(home["lot"].pk)
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    page = _ask(home, "payoff_sale")
    _issue(page, home["treasurer"])
    if account_first:
        # Dated the day of the sale, which is recorded after it: it stays the seller's.
        _pay(home, 4500, "7001", seller, page)
        # Any other payment dated that day is the buyer's, as before.
        _pay(home, 1500, "8001")
    community.transfer_lot(
        lot=home["lot"],
        new_owners=[person],
        transfer_date=timezone.localdate(),
        contribution={"method": "closing", "check_reference": "7001"},
        actor=SYSTEM,
    )
    if not account_first:
        _pay(home, 4500, "7001", seller, page)
        with pytest.raises(services.LedgerError, match="already recorded"):
            _pay(home, 4500, "7001", seller)
    paid = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.PAYMENT, reference="7001")
    assert sorted(paid.values_list("amount_cents", flat=True)) == [-20000, -4500]
    assert paid.get(amount_cents=-4500).account_id == seller
    buyers = current_account_id(home["lot"].pk)
    with pytest.raises(services.LedgerError, match="already recorded"):
        _pay(home, 20000, "7001", buyers)  # the contribution's own check again
    if account_first:
        moved = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.PAYMENT, reference="8001")
        assert moved.filter(account_id=buyers, amount_cents=-1500).exists()


def test_verify_names_the_page(client, home):
    from django.core.files.uploadedfile import SimpleUploadedFile

    obj = _ask(home)
    _issue(obj, home["treasurer"])
    client.force_login(home["treasurer"])
    copy = SimpleUploadedFile("copy.pdf", _stored(obj), "application/pdf")
    page = client.post(reverse("signature_verify"), {"copy": copy}).content.decode()
    assert f"payoff page {obj.number_label}" in page
    assert PdfReader(io.BytesIO(_stored(obj))).metadata.title == f"Payoff page {obj.number_label}"


# --- What the first release review found ---------------------------------------------------


def _late_by_itself(home, settings, cents="2500", grace="15"):
    settings.LEDGER_LATE_FEES_ENABLED = True
    _rule(late_fee__cents=cents, late_fee__grace_days=grace)
    _automatic_late_fees(home)


@pytest.mark.parametrize("why", ["waived", "over"])
def test_no_late_fee_the_daily_job_would_not_post(home, mid_month, settings, monkeypatch, why):
    """SIR-501: waived on Month close, or over what the board approved."""
    from ledger.books import close
    from operations import standing

    _late_by_itself(home, settings)
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    obj = _ask(home)
    assert len(payoff.figures(obj, mid_month).added) == 1
    if why == "waived":
        monkeypatch.setattr(close, "waived_late_fee_lots", lambda period: {home["lot"].pk})
    else:
        real = standing.in_force
        monkeypatch.setattr(
            standing,
            "in_force",
            lambda *a, **k: (r := real(*a, **k)) and _with(r, fee_cents=2400),
        )
    assert payoff.figures(obj, mid_month).added == []


def _with(state, **limits):
    from types import SimpleNamespace

    return SimpleNamespace(limits={**state.limits, **limits})


def test_the_total_has_this_months_dues_before_they_are_posted(home, mid_month, settings):
    """SIR-502: due on the 1st, not posted yet on the 10th."""
    _late_by_itself(home, settings)
    _charge(home, 4500, datetime.date(2027, 4, 1), period="2027-04")
    _charge(home, -4500, datetime.date(2027, 4, 2), kind=EntryKind.PAYMENT)
    p = payoff.figures(_ask(home), mid_month)
    assert [d for _t, d, _c in p.coming] == [datetime.date(2027, 5, 1), datetime.date(2027, 6, 1)]
    # The grace days count from the day it is posted: today at the earliest.
    assert [d for _t, d, _c in p.added] == [datetime.date(2027, 5, 26)]
    assert p.total_cents == 9000 + 2500


def test_nothing_is_added_for_a_month_before_the_portals_first_charge(home, mid_month):
    p = payoff.figures(_ask(home), mid_month)
    assert [d for _t, d, _c in p.coming] == [datetime.date(2027, 6, 1)]


def test_no_late_fee_for_a_month_paid_ahead_when_an_old_fee_took_part(home, mid_month, settings):
    """BUG-007: the daily job charges none for June either (D-LAW-ORDER)."""
    _late_by_itself(home, settings, grace="5")
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    _charge(home, 2500, datetime.date(2027, 5, 2), kind=EntryKind.LATE_FEE, period="2027-04")
    services.record_payment(
        lot=home["lot"],
        amount_cents=9000,
        received_on=datetime.date(2027, 5, 3),
        method="check",
        reference="102",
        actor=home["treasurer"],
    )
    p = payoff.figures(_ask(home), mid_month)
    assert (p.balance_cents, p.added) == (-2000, [])
    assert p.total_cents == 2500


def test_a_second_check_is_an_everyday_one_until_the_first_is_reversed(client, home):
    """BUG-008, SEC-001: one page is paid by one check, and keeps its link to it."""
    from core.scoping import system_access

    _rule(payments__accept_checks="yes", payments__check_fee_cents="500")
    obj = _ask(home)
    _issue(obj, home["treasurer"])
    fees = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.OTHER_CHARGE)
    _pay(home, 1000, "5001", closing=obj)
    _pay(home, 1100, "5002", closing=obj)
    assert fees.count() == 1
    obj.refresh_from_db()
    assert obj.closing_payment.reference == "5001"
    client.force_login(home["treasurer"])
    detail = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert "closing-check-recorded" in detail and f"?payoff={obj.pk}" not in detail
    with system_access("t"):
        services.reverse_entry(obj.closing_payment, reason="Came back", actor=home["treasurer"])
    _pay(home, 1200, "5003", closing=obj)
    obj.refresh_from_db()
    assert obj.closing_payment.reference == "5003"


def test_a_refinance_page_is_never_sent_after_the_home_was_sold(home):
    """EXP-001: what the former owner owed is not the buyer's to read."""
    from comms import sendable
    from community.models import Person
    from core.scoping import system_access

    obj = _ask(home)
    _issue(obj, home["treasurer"])
    assert sendable.resale_certificate(str(obj.pk), home["treasurer"]) is not None
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=home["lot"], new_owners=[person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    assert sendable.resale_certificate(str(obj.pk), home["treasurer"]) is None


def test_no_late_fee_for_a_coming_month_already_paid_in_full(home, mid_month, settings):
    """SIR-604: an older month took the money, and June isn't posted yet."""
    _late_by_itself(home, settings, grace="5")
    _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    today = datetime.date(2027, 5, 25)
    services.record_payment(
        lot=home["lot"],
        amount_cents=4500,
        received_on=today,
        method="check",
        reference="103",
        actor=home["treasurer"],
    )
    p = payoff.figures(_ask(home), today)
    assert [d for _t, d, _c in p.coming] == [datetime.date(2027, 6, 1)]
    assert p.added == [] and p.total_cents == 4500


def test_dues_taken_back_on_purpose_are_not_in_the_total(home, mid_month):
    """SIR-605: a reversed month is never charged again."""
    from core.scoping import system_access

    entry = _charge(home, 4500, datetime.date(2027, 5, 1), period="2027-05")
    with system_access("t"):
        services.reverse_entry(entry, reason="Waived", actor=home["treasurer"])
    p = payoff.figures(_ask(home), mid_month)
    assert [d for _t, d, _c in p.coming] == [datetime.date(2027, 6, 1)]


def test_a_closing_check_stays_the_sellers_when_the_sale_was_recorded_meanwhile(home):
    """The form was open before the sale, so it names no account."""
    from community.models import Person
    from core.scoping import system_access

    obj = _ask(home, "payoff_sale")
    _issue(obj, home["treasurer"])
    with system_access("t"):
        person = Person.objects.get(user=make_member())
    community.transfer_lot(
        lot=home["lot"],
        new_owners=[person],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    entry = _pay(home, 1000, "6001", closing=obj)
    obj.refresh_from_db()
    assert entry.account_id == obj.account_id and obj.closing_payment == entry
    assert _pay(home, 1100, "6002", closing=obj).account_id != obj.account_id  # an everyday one
