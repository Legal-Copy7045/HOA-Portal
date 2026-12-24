"""Catch-up #399, the books' side: charge-backs, possible double payments and
the owner suggestions of Bank matching. Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Person
from community.tests.factories import make_member
from core.scoping import system_access
from ledger import chargebacks, double_payments, services
from ledger.bankfeeds import owner_hints
from ledger.bankfeeds import services as bank_services
from ledger.bankfeeds.base import BankFeedError
from ledger.bankfeeds.matching import active_matches
from ledger.chargebacks import ChargeBackError
from ledger.models_adjustments import ChargeBack, CitationKind
from ledger.tests.test_chargebacks import _propose
from ledger.tests.test_chargebacks import w as cb_w  # noqa: F401
from ledger.tests.test_double_payments import _dues, _outside
from ledger.tests.test_double_payments import w as dp_w  # noqa: F401
from ledger.tests.test_finextras import TODAY, _claim, _line
from ledger.tests.test_finextras import w as fx_w  # noqa: F401
from ledger.tests.test_owner_deposit_hints import _owner_suggestions
from ledger.tests.test_owner_deposit_hints import w as oh_w  # noqa: F401
from operations.demo_files import sample_pdf

pytestmark = pytest.mark.django_db


# --- Charge-backs ---------------------------------------------------------------------------


def test_a_long_cost_is_shortened_never_its_rule():
    rule = "Resolution 2027-04 " + "x" * 60
    cb = ChargeBack(description="d" * 160, citation_kind=CitationKind.POLICY, citation=rule)
    text = chargebacks.entry_text(cb)
    assert len(text) <= 200 and text.endswith(f"({cb.citation_text})") and "…" in text
    cb.description = "Sign repair"
    assert chargebacks.entry_text(cb) == f"Charge-back: Sign repair ({cb.citation_text})"


def test_a_rule_too_long_for_the_statement_is_refused(cb_w):  # noqa: F811
    with pytest.raises(ChargeBackError, match="Shorten the rule"):
        chargebacks.propose(
            lot=cb_w.lot_a,
            amount_cents=100,
            description="Sign repair",
            citation_kind="policy",
            citation="r" * 160,
            actor=cb_w.board,
        )


def test_the_same_press_twice_makes_one_chargeback(cb_w):  # noqa: F811
    one = _propose(cb_w)
    assert _propose(cb_w).pk == one.pk
    assert _propose(cb_w, cents=12_501).pk != one.pk
    later = timezone.now() + chargebacks.REPEATED + datetime.timedelta(seconds=5)
    with mock.patch.object(chargebacks.timezone, "now", return_value=later):
        assert _propose(cb_w).pk != one.pk  # a second, equal cost


def test_a_withdrawn_chargeback_can_be_proposed_again_with_its_file(cb_w):  # noqa: F811
    from documents.attachments import attachments_for

    first = _propose(cb_w)
    # The same press with a file the first one lacked: the file goes on the first.
    assert _propose(cb_w, document=sample_pdf("bill.pdf")).pk == first.pk
    assert attachments_for(first).count() == 1
    chargebacks.refuse(first, note="Wrong file", actor=cb_w.board)  # taken back
    second = _propose(cb_w, document=sample_pdf("bill.pdf"))
    assert second.pk != first.pk and chargebacks.status(second) == "waiting"
    assert attachments_for(second).count() == 1


def test_a_file_sent_after_the_approval_is_not_added(cb_w):  # noqa: F811
    from documents.attachments import attachments_for

    cb = _propose(cb_w)
    chargebacks.approve(cb, actor=cb_w.board2)
    assert _propose(cb_w, document=sample_pdf("bill.pdf")).pk == cb.pk
    assert not attachments_for(cb).exists()


def test_a_moved_chargeback_can_still_be_reversed(client, cb_w):  # noqa: F811
    today = timezone.localdate()
    cb = _propose(cb_w, charge_on=today - datetime.timedelta(days=5))
    entry = chargebacks.approve(cb, actor=cb_w.board2).entry
    buyer = make_member()
    with system_access("t"):
        person = Person.objects.get(user=buyer)
    # A sale recorded with an earlier date moves it to the buyer's account.
    community.transfer_lot(
        cb_w.lot_a,
        new_owners=[person],
        transfer_date=today - datetime.timedelta(days=10),
        actor=cb_w.board,
    )
    copy = services.live_copy(entry)
    assert copy is not None and copy.pk != entry.pk
    assert chargebacks.is_chargeback_entry(copy)
    client.force_login(cb_w.board2)
    url = reverse("chargeback_detail", args=[cb.pk])
    context = client.get(url).context
    assert context["reversed"] is False and context["can_reverse"]
    chargebacks.reverse(cb, reason="Charged in error", actor=cb_w.board2)
    assert services.live_copy(entry) is None
    context = client.get(url).context
    assert context["reversed"] is True and not context["can_reverse"]


# --- Possible double payments ----------------------------------------------------------------


def test_a_large_refund_is_left_for_the_month_that_needs_it():
    class _E:
        def __init__(self, on):
            self.posted_on = on

    jan, feb, mar = (datetime.date(2027, m, 5) for m in (1, 2, 3))
    over = [(1, "2027-01", [_E(jan)], 4_500, None), (1, "2027-02", [_E(feb)], 9_000, None)]
    refunds = {1: [(10, mar, 9_000), (11, mar, 4_500)]}
    assert double_payments._refunded(over, refunds) == {(1, "2027-01"), (1, "2027-02")}
    # One refund answers for one month, and never for one after it.
    assert double_payments._refunded(over, {1: [(10, mar, 9_000)]}) == {(1, "2027-01")}
    assert double_payments._refunded(over, {1: [(10, jan, 9_000)]}) == {(1, "2027-01")}
    assert double_payments._refunded(over, {2: [(10, mar, 9_000)]}) == set()


def test_each_flagged_month_keeps_its_own_figures(dp_w):  # noqa: F811
    day = dp_w["day"]
    _dues(dp_w["lot_a"], day)
    for _ in range(2):
        _outside(dp_w, dp_w["lot_a"], day)
    for _ in range(3):
        _outside(dp_w, dp_w["lot_b"], day)
    figures = {f.lot.pk: (f.charges_cents, f.paid_cents) for f in double_payments.flags()}
    assert figures == {
        dp_w["lot_a"].pk: (4_500, 9_000),
        dp_w["lot_b"].pk: (0, 13_500),
    }


# --- Bank matching: the owner suggestions ----------------------------------------------------


def _pick(w):
    hint = _owner_suggestions(w)[0]
    line = hint["line"]
    return line, hint["hint"]


def test_a_line_taken_back_meanwhile_is_not_matched(oh_w):  # noqa: F811
    line, h = _pick(oh_w)
    with (
        mock.patch.object(bank_services, "is_voided", return_value=True),
        pytest.raises(BankFeedError),
    ):
        owner_hints.confirm(line, lot_id=h.lot_id, account_id=h.account_id, actor=oh_w["board"])
    assert not active_matches().exists()


def test_a_deposit_of_a_closed_month_is_not_moved_by_an_owner_match(oh_w):  # noqa: F811
    from ledger.books import close

    line, h = _pick(oh_w)
    old = mock.Mock(object_id=1, on=datetime.date(2026, 9, 30))
    asked = []

    def refuse(_line, on, *, error):
        asked.append(on)
        if on == old.on:
            raise error("closed")

    with (
        mock.patch.object(owner_hints, "_deposit_for", return_value=old),
        mock.patch.object(close, "refuse_match_into_closed", refuse),
        pytest.raises(BankFeedError, match="closed"),
    ):
        owner_hints.confirm(line, lot_id=h.lot_id, account_id=h.account_id, actor=oh_w["board"])
    assert asked[-1] == old.on and not active_matches().exists()


# --- Bank lines -----------------------------------------------------------------------------


def test_the_bank_is_known_from_the_primary_accounts_first_line(fx_w):  # noqa: F811
    assert bank_services.lines_from() is None
    old, new = TODAY - datetime.timedelta(days=300), TODAY - datetime.timedelta(days=30)
    _line(fx_w["rs"], old, 100)
    assert bank_services.lines_from() == old  # nothing better is known
    _line(fx_w["op"], new, 100)
    assert bank_services.lines_from() == new  # payouts land in the primary account
    _line(fx_w["rs"], TODAY, 100)
    assert bank_services.lines_through() == new  # its days not reported yet aren't judged


@pytest.mark.parametrize("days", [2, 60])
def test_a_deposit_takes_the_place_of_its_typed_receipt(client, fx_w, days):  # noqa: F811
    from core.models import FeatureSetting
    from operations import insurance_claims as ic

    FeatureSetting.objects.create(key="insurance_claims", enabled=True)
    claim = _claim(fx_w)
    typed_on = TODAY - datetime.timedelta(days=days)
    ic.record_money(claim, kind="received", amount_cents=2_500, on=typed_on, actor=fx_w["manager"])
    deposit = _line(fx_w["op"], TODAY, 2_500, "INSURER PAYMENT")
    client.force_login(fx_w["manager"])
    page = client.post(
        reverse("insurance_claim_detail", args=[claim.pk]),
        {"do": "proceeds", "line": deposit.pk, "fund": "operating"},
        follow=True,
    ).content.decode()
    near = days == 2
    assert ic.money_totals(claim)["received"] == (2_500 if near else 5_000)
    assert ("was taken as this deposit and counts once" in page) is near
