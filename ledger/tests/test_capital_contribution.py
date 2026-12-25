"""Capital contribution on a sale (0.55.0): the governing rules, the resale
certificate, the buyer's charge (or collection at closing), the exemption by
a second board member, the books, owner pages and cross-owner access."""

from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, InternalError, ProgrammingError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Account, Role
from community.services import CommunityError
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import capital_contribution as cc
from ledger import services
from ledger.books.journal import sum_lines
from ledger.models import (
    CapitalContribution,
    CapitalContributionDecision,
    EntryKind,
    LedgerEntry,
)
from ledger.tests.accounting_invariants import assert_journal, assert_lot_books

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _rule(key, value, citation="Declaration §8.12 (test)"):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


@pytest.fixture
def w():
    _rule("resale.capital_contribution_cents", "50000")
    lot = LotFactory(street_address="7 Delta Way")
    other_lot = LotFactory(street_address="8 Delta Way")
    seller = make_member(lots=[lot])
    other_owner = make_member(lots=[other_lot])
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    return {
        "lot": lot,
        "other_lot": other_lot,
        "seller": seller,
        "other_owner": other_owner,
        "board": board,
        "board2": board2,
        "manager": manager,
    }


def _account(lot) -> Account:
    with system_access("t"):
        return Account.objects.active().get(lot=lot)


def _sell(w, *, buyer=None, actor=None, **contribution):
    lot = w["lot"]
    old = _account(lot)
    buyer = buyer or make_member()
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=days_ago(1),
            contribution=contribution or None,
            actor=actor or w["board"],
        )
    return old, _account(lot), buyer


def _entries(account):
    with system_access("t"):
        return list(LedgerEntry.objects.filter(account=account).order_by("id"))


def _contribution(account) -> CapitalContribution:
    with system_access("t"):
        return CapitalContribution.objects.get(account=account)


# --- The rules -----------------------------------------------------------------------------


def test_no_rule_no_contribution(w):
    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    assert cc.terms(TODAY) is None
    _old, new, _buyer = _sell(w)
    assert _entries(new) == []
    with system_access("t"):
        assert not CapitalContribution.objects.exists()


def test_months_of_assessments_and_fund(w):
    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    _rule("dues.monthly_cents", "15000", "Budget 2026")
    _rule("resale.capital_contribution_months", "2")
    t = cc.terms(TODAY)
    assert t.amount_cents == 30000 and t.fund == "reserve"
    assert "2 months of the $150.00" in t.basis
    assert t.citation == "Declaration §8.12 (test)"


def test_the_fund_defaults_to_the_reserve_and_the_exemptions_to_the_declarations_list(w):
    t = cc.terms(TODAY)
    assert t.fund == "reserve"
    assert [k for k, _ in t.exemptions] == ["spouse", "trust", "estate"]


# --- The resale certificate ------------------------------------------------------------------


def test_the_certificate_states_the_contribution_due(w, client):
    req = services.request_resale(lot=w["lot"], requester_name="Seller", actor=w["seller"])
    text = " ".join(pdf_text(services.resale_certificate(req)).split())
    assert "capital contribution of $500.00" in text
    assert "reserve fund" in text and "Declaration §8.12 (test)" in text
    client.force_login(w["manager"])
    page = client.get(reverse("resale_detail", args=[req.pk])).content.decode()
    assert 'data-testid="capital-contribution-due"' in page and "$500.00" in page


def test_no_contribution_no_certificate_line(w):
    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    req = services.request_resale(lot=w["lot"], requester_name="Seller", actor=w["seller"])
    assert "capital contribution" not in pdf_text(services.resale_certificate(req)).lower()


# --- Charged to the buyer --------------------------------------------------------------------


def test_the_buyer_is_charged_and_the_seller_is_not(w, client):
    old, new, buyer = _sell(w)
    assert old.pk != new.pk
    [charge] = _entries(new)
    assert charge.kind == EntryKind.CAPITAL_CONTRIBUTION and charge.amount_cents == 50000
    assert charge.posted_on == days_ago(1)
    assert "reserve fund" in charge.description and "§8.12" in charge.description
    assert not [e for e in _entries(old) if e.kind == EntryKind.CAPITAL_CONTRIBUTION]
    assert services.balance(w["lot"].pk, account=new.pk) == 50000
    c = _contribution(new)
    assert c.seller_account_id == old.pk and cc.status(c) == "charged"
    event = AuditEvent.objects.get(action="capital_contribution.recorded")
    assert event.metadata == {
        "lot_id": w["lot"].pk,
        "method": "charge",
        "amount_cents": 50000,
        "fund": "reserve",
    }
    # The buyer sees it on their account, with the citation.
    client.force_login(buyer)
    page = client.get(reverse("my_account")).content.decode()
    assert "Capital contribution to the reserve fund (Declaration §8.12 (test))" in page
    assert "$500.00" in page
    # The seller does not (their account and My history).
    client.force_login(w["seller"])
    page = client.get(reverse("my_history")).content.decode()
    assert "Capital contribution" not in page


def test_collected_at_closing_by_the_title_company(w):
    _old, new, _buyer = _sell(w, method="closing", check_reference="40211")
    _charge, payment = _entries(new)
    assert payment.kind == EntryKind.PAYMENT and payment.amount_cents == -50000
    assert payment.reference == "40211"
    assert services.balance(w["lot"].pk, account=new.pk) == 0
    assert cc.status(_contribution(new)) == "paid_at_closing"
    assert_lot_books()


@pytest.mark.parametrize("ref", ["", "021000021123456789", "x" * 50])
def test_closing_needs_a_check_number_never_a_bank_account_number(w, ref):
    with pytest.raises(CommunityError):
        _sell(w, method="closing", check_reference=ref)
    # Nothing happened: the sale rolled back with it.
    assert _account(w["lot"]).pk is not None
    with system_access("t"):
        assert not CapitalContribution.objects.exists()
        assert not LedgerEntry.objects.filter(reference__contains="0210000").exists()


def test_a_household_carrying_on_pays_nothing(w):
    spouse = make_member()
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            w["lot"],
            new_owners=[w["seller"].person, spouse.person],
            transfer_date=days_ago(1),
            actor=w["board"],
        )
    with system_access("t"):
        assert not CapitalContribution.objects.exists()


# --- The books --------------------------------------------------------------------------------


def test_the_books_credit_capital_contributions_in_the_reserve_fund(w):
    _old, new, _buyer = _sell(w)
    from ledger.accounting import journal_lines

    lines = [ln for ln in journal_lines(days_ago(30), TODAY) if ln.ref == f"L{_entries(new)[0].pk}"]
    credit = next(ln for ln in lines if ln.credit)
    debit = next(ln for ln in lines if ln.debit)
    assert credit.account == "4600 Capital contributions" and credit.fund == "reserve"
    assert credit.credit == 50000
    assert debit.account == "1200 Owner receivables" and debit.fund == "operating"
    # Each fund balances by itself (interfund lines), and the journal balances.
    b = sum_lines(lines)
    for fund in b.funds():
        assert sum(v for (f, _a), v in b.net.items() if f == fund) == 0, fund
    assert_journal()


def test_the_account_is_in_the_chart_and_the_accounting_setup(w):
    from ledger import accounting, chart
    from ledger.models import AccountingSetup

    assert AccountingSetup.get().accounts()["capital_contrib"] == "4600 Capital contributions"
    assert "capital_contrib" in accounting.standard_accounts()
    chart.sync()
    account = chart.resolve("4600 Capital contributions")
    assert account is not None and account.kind == "income"


# --- The exemption ---------------------------------------------------------------------------


def _exempt(w, **kw):
    kw.setdefault("exemption", "spouse")
    kw.setdefault("exemption_reason", "Deed to the owner's spouse")
    return _sell(w, method="exempt", **kw)


def test_an_exemption_charges_nothing_until_a_second_board_member_decides(w):
    _old, new, _buyer = _exempt(w)
    assert _entries(new) == []
    c = _contribution(new)
    assert cc.status(c) == "awaiting"
    # The board member who recorded the transfer cannot approve it.
    with pytest.raises(cc.ContributionError, match="another board member"):
        cc.decide(c, approve=True, actor=w["board"])
    # The manager never decides.
    with pytest.raises(PermissionDenied):
        cc.decide(c, approve=True, actor=w["manager"])
    cc.decide(c, approve=True, note="Spouse per deed", actor=w["board2"])
    assert cc.status(c) == "exempt"
    assert _entries(new) == []
    with pytest.raises(cc.ContributionError, match="Only an exemption waiting"):
        cc.decide(c, approve=False, note="x", actor=w["board2"])
    event = AuditEvent.objects.get(action="capital_contribution.exemption_decided")
    assert event.metadata == {"lot_id": w["lot"].pk, "approved": True, "alone": False}


def test_a_declined_exemption_charges_the_buyer(w):
    _old, new, _buyer = _exempt(w)
    c = _contribution(new)
    with pytest.raises(cc.ContributionError, match="Say why"):
        cc.decide(c, approve=False, actor=w["board2"])
    cc.decide(c, approve=False, note="Not a spouse", actor=w["board2"])
    assert cc.status(c) == "charged_after_decline"
    [charge] = _entries(new)
    assert charge.kind == EntryKind.CAPITAL_CONTRIBUTION and charge.amount_cents == 50000


@pytest.mark.parametrize(
    "kw",
    [
        {"exemption": "family"},  # not in the Declaration's list
        {"exemption": ""},
        {"exemption_reason": ""},
    ],
)
def test_an_exemption_needs_a_listed_kind_and_a_reason(w, kw):
    with pytest.raises(CommunityError):
        _exempt(w, **kw)


def test_setup_mode_lets_one_board_member_decide_alone_with_a_fresh_factor(w, rf):
    _old, new, _buyer = _exempt(w)
    c = _contribution(new)
    request = rf.post("/")
    with mock.patch("core.approval_rules._setup_alone", return_value=True):
        cc.decide(c, approve=True, actor=w["board"], request=request)
    from core import setup_mode

    assert setup_mode.approved_alone(c, "capital_contribution.decide")


def test_nobody_decides_on_their_own_sale(w):
    # A board member who is the buyer.
    buyer_board = make_member(board=True)
    _old, new, _ = _exempt(w, buyer=buyer_board)
    c = _contribution(new)
    with pytest.raises(cc.ContributionError):
        cc.decide(c, approve=True, actor=buyer_board)
    assert cc.status(c) == "awaiting"
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_a_selling_board_member_does_not_decide_either(w):
    lot = LotFactory(street_address="9 Delta Way")
    seller_board = make_member(board=True, lots=[lot])
    buyer = make_member()
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=days_ago(1),
            contribution={
                "method": "exempt",
                "exemption": "estate",
                "exemption_reason": "To the heirs",
            },
            actor=w["board"],
        )
    c = _contribution(_account(lot))
    with pytest.raises(cc.ContributionError):
        cc.decide(c, approve=True, actor=seller_board)


def test_my_items_lists_the_exemption_for_the_other_board_member_only(w):
    from core.my_items import items_for

    _exempt(w)
    titles = [i.title for i in items_for(w["board2"])]
    assert any("Capital contribution exemption" in t for t in titles)
    titles = [i.title for i in items_for(w["board"])]
    assert not any("Capital contribution exemption" in t for t in titles)


def test_the_decision_page(w, client):
    _old, new, _buyer = _exempt(w)
    c = _contribution(new)
    url = reverse("capital_contribution_detail", args=[c.pk])
    client.force_login(w["board2"])
    page = client.get(url).content.decode()
    assert "Approve exemption" in page and "Deed to the owner&#x27;s spouse" in page
    response = client.post(
        reverse("capital_contribution_decide", args=[c.pk]), {"decision": "decline", "note": "No"}
    )
    assert response.status_code == 302
    assert cc.status(c) == "charged_after_decline"
    # The manager reads it but has no buttons.
    client.force_login(w["manager"])
    page = client.get(url).content.decode()
    assert "Approve exemption" not in page


# --- Cross-owner and append-only -----------------------------------------------------------


def test_owners_reach_no_contribution_page(w, client):
    _old, new, buyer = _exempt(w)
    c = _contribution(new)
    for user in (buyer, w["other_owner"], w["seller"]):
        client.force_login(user)
        assert client.get(reverse("capital_contribution_detail", args=[c.pk])).status_code in (
            403,
            404,
        )
        response = client.post(
            reverse("capital_contribution_decide", args=[c.pk]), {"decision": "approve"}
        )
        assert response.status_code in (403, 404)
    assert cc.status(c) == "awaiting"
    # The other owner's account shows nothing of it.
    client.force_login(w["other_owner"])
    assert "Capital contribution" not in client.get(reverse("my_account")).content.decode()


def test_the_records_are_append_only(w):
    _old, new, _buyer = _exempt(w)
    c = _contribution(new)
    cc.decide(c, approve=True, actor=w["board2"])
    with pytest.raises(AppendOnlyError):
        c.save()
    with system_access("t"):
        decision = CapitalContributionDecision.objects.get(contribution=c)
    with pytest.raises(AppendOnlyError):
        decision.delete()
    for table in ("ledger_capitalcontribution", "ledger_capitalcontributiondecision"):
        with (
            pytest.raises((InternalError, ProgrammingError)),
            transaction.atomic(),
            connection.cursor() as cur,
        ):
            cur.execute(f'UPDATE "{table}" SET id = id')  # nosec B608


def test_one_contribution_per_sale(w):
    _old, new, _buyer = _sell(w)
    with pytest.raises((IntegrityError, cc.ContributionError)):
        cc.record_on_transfer(lot=w["lot"], account=new, transfer_date=TODAY, actor=w["board"])


# --- The home page: contributions and the seller's credit ------------------------------------


def test_the_home_page_shows_the_contribution_and_the_sellers_credit(w, client):
    from core import features

    features.set_feature("disbursements", True, actor=SYSTEM)
    services.record_payment(
        lot=w["lot"],
        amount_cents=2500,
        received_on=days_ago(10),
        reference="77",
        actor=w["board"],
    )
    old, _new, _buyer = _sell(w)
    client.force_login(w["board2"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="capital-contributions"' in page
    assert "Seller has $25.00 credit" in page
    assert f"?kind=refund&amp;account={old.pk}" in page
    # An owner never sees either.
    client.force_login(w["other_owner"])
    assert client.get(reverse("lot_detail", args=[w["lot"].pk])).status_code in (403, 404)


def test_the_transfer_form_asks_how_the_contribution_is_settled(w, client):
    client.force_login(w["board"])
    # Transfer to new owner (owner 2026-12-01): step 1 asks it.
    page = client.get(reverse("lot_transfer_sale", args=[w["lot"].pk])).content.decode()
    assert 'name="contribution_method"' in page and "$500.00, paid by the buyer" in page
    buyer = make_member()
    with mock.patch("community.tasks.notify_board.defer"):
        response = client.post(
            reverse("lot_transfer", args=[w["lot"].pk]),
            {
                "new_owners": [buyer.person.pk],
                "transfer_date": TODAY.isoformat(),
                "contribution_method": "closing",
                "check_reference": "5512",
            },
        )
    assert response.status_code == 302
    assert cc.status(_contribution(_account(w["lot"]))) == "paid_at_closing"


def test_seller_credit_link_is_not_shown_without_a_credit(w, client):
    _sell(w)
    client.force_login(w["board2"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    assert "Seller has" not in page


def test_person_factory_buyer_without_login(w):
    """A buyer recorded without a login is charged the same."""
    lot = w["lot"]
    buyer = PersonFactory()
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(lot, new_owners=[buyer], transfer_date=TODAY, actor=w["board"])
    assert _entries(_account(lot))[0].amount_cents == 50000


# --- Review 0.85.0 (Info 14): no exemption recorded by the portal itself ------------------


def test_the_portal_itself_never_records_an_exemption(w):
    """An exemption is decided by a board member other than the one who recorded
    it; recorded by the system (no recorder), one board member would decide it
    alone, so the service refuses it and writes nothing."""
    account = _account(w["lot"])
    with pytest.raises(cc.ContributionError, match="never by the portal itself"):
        cc.record_on_transfer(
            lot=w["lot"],
            account=account,
            transfer_date=days_ago(1),
            method="exempt",
            exemption="spouse",
            exemption_reason="Spouse per deed",
            actor=SYSTEM,
        )
    with system_access("t"):
        assert not CapitalContribution.objects.filter(lot=w["lot"]).exists()
    assert not AuditEvent.objects.filter(action__startswith="capital_contribution.").exists()


def test_the_portal_still_records_a_charged_contribution_with_no_recorder(w):
    account = _account(w["lot"])
    c = cc.record_on_transfer(
        lot=w["lot"], account=account, transfer_date=days_ago(1), actor=SYSTEM
    )
    assert c is not None and c.recorded_by_id is None and c.method == "charge"


def test_capital_contributions_always_go_to_the_reserve_fund(w):
    # Owner 2026-12-12 (D-CAPRES): "Capital contributions should never hit the
    # P+L, they should go straight to Reserve". The operating choice is gone,
    # and a value saved before then is ignored.
    from community.models import GoverningRule

    with pytest.raises(community.CommunityError):
        _rule("resale.capital_contribution_fund", "operating")
    GoverningRule.objects.update_or_create(
        key="resale.capital_contribution_fund", defaults={"value": "operating"}
    )
    assert cc.terms(TODAY).fund == "reserve"


def test_months_of_assessments_use_the_amount_in_effect_today(w):
    """CodeRabbit sweep (ledger-money-1): an adopted budget changes the
    schedule, not the starting rule; the contribution follows the schedule."""
    import datetime

    from django.utils import timezone

    from ledger.models_dues import AssessmentRate, RateSource

    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    _rule("dues.monthly_cents", "15000", "Budget 2026")
    _rule("resale.capital_contribution_months", "2")
    today = timezone.localdate()
    AssessmentRate.objects.create(
        amount_cents=18000,
        effective_month=datetime.date(today.year, today.month, 1),
        source=RateSource.RULE,
        citation="Resolution 2026-9 (test)",
        created_by=w["board"],
    )
    t = cc.terms(TODAY)
    assert t.amount_cents == 36000
    assert "$180.00" in t.basis


def test_the_certificate_states_the_amount_for_the_expected_settlement(w, client):
    """Stand-in SIR-921: the buyer is charged the transfer date's amount, so the
    certificate and the resale page say which date theirs is for."""
    import datetime

    from ledger.models_dues import AssessmentRate, RateSource

    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    _rule("dues.monthly_cents", "15000", "Budget 2026")
    _rule("resale.capital_contribution_months", "2")
    ahead = (TODAY.replace(day=1) + datetime.timedelta(days=40)).replace(day=5)
    AssessmentRate.objects.create(
        amount_cents=18000,
        effective_month=ahead.replace(day=1),
        source=RateSource.RULE,
        citation="Resolution 2026-9 (test)",
        created_by=w["board"],
    )

    def said(lot, owner, settles):
        req = services.request_resale(
            lot=w[lot], requester_name="Seller", expected_settlement=settles, actor=w[owner]
        )
        client.force_login(w["manager"])
        page = client.get(reverse("resale_detail", args=[req.pk])).content.decode()
        text = " ".join(pdf_text(services.resale_certificate(req)).split())
        return text, " ".join(page.split())

    for text in said("lot", "seller", ahead):
        assert "capital contribution of $360.00" in text and "transfer on" in text
        assert "$300.00" not in text
    for text in said("other_lot", "other_owner", None):  # not known: today's, and the change ahead
        assert "capital contribution of $300.00" in text and "it is $360.00" in text


def test_a_sale_dated_before_the_first_monthly_amount_still_carries_one(w):
    """Stand-in SIR-903: the first budget's amount, not silently none."""
    import datetime

    from ledger.models_dues import AssessmentRate, RateSource

    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    _rule("resale.capital_contribution_months", "2")
    AssessmentRate.objects.create(
        amount_cents=18000,
        effective_month=TODAY.replace(day=1),
        source=RateSource.RULE,
        citation="Budget (test)",
        created_by=w["board"],
    )
    before = TODAY.replace(day=1) - datetime.timedelta(days=3)
    assert cc.terms(before).amount_cents == 36000


def test_a_month_the_schedule_sets_to_nothing_charges_nothing(w):
    """CodeRabbit on PR 463: today's amount stands in only before the first scheduled one,
    never for a month whose row is $0."""
    import datetime

    from ledger.models_dues import AssessmentRate, RateSource

    community.set_rule(key="resale.capital_contribution_cents", value="", citation="", actor=SYSTEM)
    _rule("resale.capital_contribution_months", "2")
    this_month = TODAY.replace(day=1)
    later = (this_month + datetime.timedelta(days=70)).replace(day=1)
    for cents, month in ((18000, this_month), (0, later)):
        AssessmentRate.objects.create(
            amount_cents=cents,
            effective_month=month,
            source=RateSource.RULE,
            citation="Budget (test)",
            created_by=w["board"],
        )
    assert cc.terms(TODAY).amount_cents == 36000
    assert "it is nothing." in cc.date_words(cc.terms(TODAY))  # the certificate says so
    assert cc.terms(later) is None
    # A closing in the $0 month, and a later amount that brings it back (catch-up #464).
    assert cc.certificate_text(later) == ""
    back = (later + datetime.timedelta(days=40)).replace(day=1)
    AssessmentRate.objects.create(
        amount_cents=20000,
        effective_month=back,
        source=RateSource.RULE,
        citation="Budget (test)",
        created_by=w["board"],
    )
    words = cc.certificate_text(later)
    assert "No capital contribution is due" in words
    assert "$400.00 to the reserve fund" in words and f"{back:%B} 1, {back:%Y}" in words
