"""Finance scenarios: balances by configuration, charge reversals (D146),
levying a special assessment (D75), collections and automatic payments."""

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

M = P.MONTHLY_CENTS


def _balance(lot):
    from core.scoping import system_access
    from ledger import services as ledger

    with system_access("persona balance"):
        return ledger.balance(lot.pk)


# --- Balances --------------------------------------------------------------------------------


@pytest.mark.scenario("ledger.balances")
@pytest.mark.parametrize("who", [k for k in P.OWNERS if k != "buyer"])
def test_each_owners_balance_follows_their_configuration(world, who):
    want = 0
    if who == "arrears_owner":
        want = 3 * M + 2_500
    elif who == "credit_owner":
        want = -M
    for lot in world[who].lots:
        assert _balance(lot) == want, f"{who} {lot}: {_balance(lot)}"


@pytest.mark.scenario("ledger.balances")
@pytest.mark.parametrize("who", ["buyer", "former_owner"])
def test_the_sold_home_balances_across_both_accounts(world, who):
    assert _balance(world.lots["sold"]) == 0


@pytest.mark.scenario("ledger.balances")
@pytest.mark.parametrize("who", ["arrears_owner", "credit_owner"])
def test_my_account_says_what_is_owed_or_in_credit(world, as_, who):
    text = as_(who).get(reverse("my_account")).content.decode()
    assert world[who].lot.street_address in text
    amount = f"{3 * M / 100 + 25:,.2f}" if who == "arrears_owner" else f"{M / 100:,.2f}"
    assert amount in text, f"{who}: {amount} not shown"


# --- Charge reversal (D146) -----------------------------------------------------------------


def _charge(world, lot_name):
    from core.scoping import system_access
    from ledger.models import LedgerEntry

    with system_access("persona charge"):
        return LedgerEntry.objects.filter(lot=world.lots[lot_name], kind="assessment").latest("id")


@pytest.mark.scenario("ledger.charge_reversal")
@pytest.mark.parametrize("who", ["president", "treasurer", "secretary", "director"])
def test_the_manager_proposes_and_another_board_member_approves(world, effects, who):
    from core.scoping import system_access
    from ledger import charge_reversals
    from ledger.models import LedgerEntry

    entry = _charge(world, "sole_owner")
    req = charge_reversals.propose(
        entry, reason="Posted twice (persona)", actor=world.user("manager")
    )
    assert effects.audit("ledger.reversal_proposed")
    charge_reversals.approve(req, note="Agreed", actor=world.user(who))
    with system_access("persona reversal"):
        assert LedgerEntry.objects.filter(reverses_id=entry.pk).count() == 1
    assert _balance(world.lots["sole_owner"]) == -entry.amount_cents


@pytest.mark.scenario("ledger.charge_reversal")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_member_never_approves_a_reversal_on_their_own_home(world, effects, who):
    from ledger import charge_reversals

    entry = _charge(world, who)
    req = charge_reversals.propose(entry, reason="Persona own home", actor=world.user("manager"))
    with pytest.raises(Exception):  # noqa: B017 - ReversalError or PermissionDenied
        charge_reversals.approve(req, note="", actor=world.user(who))
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("ledger.charge_reversal")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "arc_reviewer", "sysadmin"])
def test_nobody_off_the_board_approves_a_reversal(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from ledger import charge_reversals

    entry = _charge(world, "two_lots_1")
    req = charge_reversals.propose(entry, reason="Persona", actor=world.user("manager"))
    effects.mark()
    with pytest.raises((PermissionDenied, charge_reversals.ReversalError)):
        charge_reversals.approve(req, note="", actor=world.user(who))
    assert not _reversed(entry), f"{who} reversed the charge"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("ledger.charge_reversal")
@pytest.mark.parametrize("who", ["auditor", "sole_owner", "arc_reviewer", "sysadmin"])
def test_nobody_off_the_board_refuses_a_reversal(world, effects, who):
    """Refusing needs only the approve permission (charge_reversals.refuse),
    so it is walked on its own; the proposal stays waiting."""
    from django.core.exceptions import PermissionDenied

    from ledger import charge_reversals

    entry = _charge(world, "two_lots_1")
    req = charge_reversals.propose(entry, reason="Persona", actor=world.user("manager"))
    effects.mark()
    with pytest.raises((PermissionDenied, charge_reversals.ReversalError)):
        charge_reversals.refuse(req, note="Not agreed (persona)", actor=world.user(who))
    from core.scoping import system_access
    from ledger.models_reversals import ChargeReversalDecision

    with system_access("persona reversal"):
        decided = ChargeReversalDecision.objects.filter(request_id=req.pk).exists()
    assert not decided, f"{who} decided the proposal"
    assert effects.nothing_changed(), effects.changes()


def _reversed(entry) -> bool:
    from core.scoping import system_access
    from ledger.models import LedgerEntry

    with system_access("persona reversal"):
        return LedgerEntry.objects.filter(reverses_id=entry.pk).exists()


@pytest.mark.scenario("ledger.charge_reversal")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "auditor", "sysadmin", "committee_chair"])
def test_only_the_manager_and_board_propose_a_reversal(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from ledger import charge_reversals

    entry = _charge(world, "two_lots_1")
    with pytest.raises((PermissionDenied, charge_reversals.ReversalError)):
        charge_reversals.propose(entry, reason="Persona", actor=world.user(who))
    assert _reversal_requests(entry) == 0
    assert effects.nothing_changed(), effects.changes()


# --- Special assessment levy (D75) ----------------------------------------------------------


def _levy_form(first_due):
    return {
        "title": "Gate repair (persona)",
        "purpose": "Replace the entrance gate motor.",
        "total_cents": "1900.00",
        "fund": "reserve",
        "installments": "1",
        "first_due": first_due.isoformat(),
        "every_months": "1",
        "resolution_ref": "R-2026-13 (persona)",
        "vote_ref": "Owners' vote 2026-11 (persona)",
    }


@pytest.mark.scenario("special_assessment.levy")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_levies_and_every_home_is_charged_its_share(world, as_, effects, who):
    from core.scoping import system_access
    from ledger.models import LedgerEntry
    from ledger.models_finance_gaps import SpecialAssessment

    today = timezone.localdate()
    response = as_(who).post(reverse("special_assessment_new"), _levy_form(today))
    assert response.status_code == 302, response.content[:1500]
    sa = SpecialAssessment.objects.latest("id")
    assert effects.audit("special_assessment.levied")[-1].actor_id == world.user(who).pk
    with system_access("persona levy"):
        charged = LedgerEntry.objects.filter(kind="special_assess", posted_on=today)
        per_lot = {e.lot_id: e.amount_cents for e in charged}
    assert set(per_lot) == {lot.pk for lot in world.lots.values()}, "a home was not charged"
    assert sum(per_lot.values()) == sa.total_cents
    # The owner of two homes is charged twice, once per home.
    assert all(world.lots[n].pk in per_lot for n in ("two_lots_1", "two_lots_2"))


@pytest.mark.scenario("special_assessment.levy")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in P.BOARD and k != "unenrolled"])
def test_nobody_off_the_board_levies(world, as_, effects, who):
    from ledger.models_finance_gaps import SpecialAssessment

    response = as_(who).post(reverse("special_assessment_new"), _levy_form(timezone.localdate()))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert not SpecialAssessment.objects.filter(title="Gate repair (persona)").exists()
    assert effects.nothing_changed(), effects.changes()


# --- Collections ---------------------------------------------------------------------------


def _case(world):
    from core.scoping import system_access
    from ledger.models import CollectionCase

    with system_access("persona case"):
        return CollectionCase.objects.get(lot=world.lots["arrears_owner"])


def _cases(lot):
    from core.scoping import system_access
    from ledger.models import CollectionCase

    with system_access("persona cases"):
        return CollectionCase.objects.filter(lot=lot).count()


@pytest.mark.scenario("collections.case")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "auditor"])
def test_the_board_and_staff_see_the_open_case_on_the_home_in_arrears(world, as_, who):
    response = as_(who).get(reverse("lot_detail", args=[world.lots["arrears_owner"].pk]))
    assert response.status_code == 200
    assert world.lots["arrears_owner"].street_address in response.content.decode()
    assert _case(world).state != "closed"


@pytest.mark.scenario("collections.case")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_the_board_and_manager_open_a_case_on_another_home(world, effects, who):
    from ledger import services as ledger

    lot = world.lots["two_lots_1"]
    case = ledger.open_case(lot=lot, notes="Persona", actor=world.user(who))
    assert case.lot_id == lot.pk and _cases(lot) == 1
    opened = effects.audit("collection.opened")
    assert opened and opened[-1].actor_id == world.user(who).pk


@pytest.mark.scenario("collections.case")
@pytest.mark.parametrize("who", ["arrears_owner", "sole_owner", "tenant", "sysadmin"])
def test_owners_and_the_sysadmin_open_no_case(world, effects, who):
    """On a home with no case, so the refusal is the permission's, not "a
    case is already open"."""
    from django.core.exceptions import PermissionDenied

    from ledger import services as ledger

    lot = world.lots["two_lots_1"]
    with pytest.raises((PermissionDenied, ledger.LedgerError)):
        ledger.open_case(lot=lot, actor=world.user(who))
    assert _cases(lot) == 0
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("collections.case", persona="treasurer")
def test_a_board_member_cannot_open_a_case_on_their_own_home(world, effects):
    from django.core.exceptions import PermissionDenied

    from ledger import services as ledger

    with pytest.raises((PermissionDenied, ledger.LedgerError)):
        ledger.open_case(lot=world.lots["treasurer"], actor=world.user("treasurer"))
    assert effects.audit("policy.own_matter_refused")
    assert _cases(world.lots["treasurer"]) == 0


# --- Automatic payments ----------------------------------------------------------------------


@pytest.mark.scenario("autopay.state")
@pytest.mark.parametrize("who", P.OWNERS)
def test_automatic_payments_are_on_for_the_autopay_owner_only(world, who):
    from core.scoping import system_access
    from payments import autopay

    with system_access("persona autopay"):
        for lot in world[who].lots:
            state = autopay.state(autopay._current_account(lot.pk).pk).status
            assert state == ("on" if who == "autopay_owner" else "off"), f"{who}: {state}"


@pytest.mark.scenario("autopay.state")
@pytest.mark.parametrize(
    "who", [*P.OWNER_LOGINS, "authorized", "view_only", "tenant", "former_owner", "manager"]
)
def test_each_person_may_pay_for_exactly_their_own_homes(world, who):
    """Who may pay, or set up automatic payments, for which home
    (payments.checkout.payable_lot_ids): the owners on the deed and the
    household members; never a view-only contact, a tenant, a former owner
    or the manager. (Online payments need a provider: the pages are covered
    by payments/tests with the Stripe fake.)"""
    from payments.checkout import payable_lot_ids

    payable = set(payable_lot_ids(world.user(who)))
    if who in (*P.OWNERS, "authorized"):
        current = {
            lot.pk for lot in world[who].lots if lot.pk != world.lots["sold"].pk or who == "buyer"
        }
        assert payable == current, f"{who} may pay for {payable}, expected {current}"
    else:
        assert payable == set(), f"{who} may pay for {payable}"


@pytest.mark.scenario("autopay.state")
@pytest.mark.parametrize(
    "who", ["sole_owner", "tenant", "view_only", "former_owner", "manager", "sysadmin"]
)
def test_another_homes_automatic_payments_page_is_404(world, as_, effects, who):
    lot = world.lots["autopay_owner"]
    response = as_(who).get(reverse("autopay", args=[lot.pk]))
    assert response.status_code in (302, 403, 404), f"{who}: {response.status_code}"
    if response.status_code == 302:
        followed = as_(who).get(reverse("autopay", args=[lot.pk]), follow=True)
        assert str(lot.pk) not in followed.redirect_chain[-1][0]
    assert "4242" not in response.content.decode(), "the card's last four showed"
    assert effects.nothing_changed(), effects.changes()


def _includes_installments(world) -> bool:
    from core.scoping import system_access
    from payments import autopay

    with system_access("persona autopay installments"):
        lot = world.lots["autopay_owner"]
        return autopay.state(autopay._current_account(lot.pk).pk).installments


def _autopay_usable(world, effects, settings):
    """Online payments and automatic payments on (the board's switches, and
    the persona suite's fake test Stripe key, as the variants set it), so a
    refusal is about the person, not a switched-off feature."""
    from core import features
    from regression.scenarios.variants import FAKE_TEST_KEY

    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = FAKE_TEST_KEY
    settings.DEPLOYMENT_STAGE = "poc"
    for key in ("online_payments", "autopay"):
        features.set_feature(key, True, actor=world.user("president"))
    effects.mark()


@pytest.mark.scenario("autopay.state", persona="autopay_owner")
def test_the_payer_includes_special_assessments_in_monthly_autopay(world, as_, effects, settings):
    """Owner 2026-12-10: "include in monthly payment", with the authorization
    ticked; audited by ids only."""
    _autopay_usable(world, effects, settings)
    lot = world.lots["autopay_owner"]
    url = reverse("autopay_installments", args=[lot.pk])
    as_("autopay_owner").post(url, {"include": "1"})
    assert not _includes_installments(world), "included without the authorization"
    response = as_("autopay_owner").post(url, {"include": "1", "authorize": "1"})
    assert response.status_code == 302
    assert _includes_installments(world)
    assert effects.audit("payments.autopay_installments_changed")


@pytest.mark.scenario("autopay.state")
@pytest.mark.parametrize(
    "who", ["sole_owner", "tenant", "view_only", "former_owner", "manager", "sysadmin"]
)
def test_nobody_else_changes_what_a_homes_autopay_pays(world, as_, effects, settings, who):
    _autopay_usable(world, effects, settings)
    lot = world.lots["autopay_owner"]
    response = as_(who).post(
        reverse("autopay_installments", args=[lot.pk]), {"include": "1", "authorize": "1"}
    )
    assert response.status_code in (302, 403, 404), f"{who}: {response.status_code}"
    assert not _includes_installments(world), f"{who} changed it"
    assert effects.nothing_changed(), effects.changes()


def _reversal_requests(entry) -> int:
    from core.scoping import system_access
    from ledger.models import ChargeReversalRequest

    with system_access("persona reversal requests"):
        return ChargeReversalRequest.objects.filter(entry=entry).count()


# --- Refund requests for online payments (D-REFUND-REQUEST, 0.137.0) --------------------------


def _online_payment(world, owner="credit_owner", cents=None):
    """An online payment of a month's charge on ``owner``'s home, recorded as
    the Stripe sync records one (the persona world has no Stripe)."""
    import datetime
    import secrets

    from core.policy import SYSTEM
    from core.scoping import system_access
    from ledger import services as ledger
    from payments.models import PendingCheckout, StripePayment

    cents = cents or M
    persona = world[owner]
    lot = persona.lot
    tag = secrets.token_hex(6)
    with system_access("persona online payment"):
        account_id = ledger.accounts.account_on(lot.pk, timezone.localdate())
        checkout = PendingCheckout.objects.create(
            nonce=secrets.token_hex(32),
            lot=lot,
            account_id=account_id,
            person=persona.person,
            user=persona.user,
            method="bank",
            base_cents=cents,
            total_cents=cents,
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
        entry = ledger.record_online_payment(
            lot=lot,
            amount_cents=cents,
            received_on=timezone.localdate(),
            payment_intent_id=f"pi_persona_{tag}",
            apply_to=[],
            account_id=account_id,
            actor=SYSTEM,
        )
        return StripePayment.objects.create(
            checkout=checkout,
            lot=lot,
            entry=entry,
            payment_intent_id=f"pi_persona_{tag}",
            charge_id=f"py_persona_{tag}",
            method="bank",
            funding="bank",
            base_cents=cents,
        )


@pytest.mark.scenario("payments.refund_request")
@pytest.mark.parametrize("who", ["president", "treasurer", "secretary", "director"])
def test_a_board_member_approves_a_refund_another_one_asked_for(world, effects, who):
    from payments import refund_requests

    payment = _online_payment(world)
    asker = "secretary" if who != "secretary" else "director"
    req = refund_requests.propose(
        payment, account_cents=M, reason="Paid twice (persona)", actor=world.user(asker)
    )
    assert effects.audit("payments.refund_requested")
    with pytest.raises(refund_requests.RefundRequestError):
        refund_requests.approve(req, actor=world.user(asker))
    refund_requests.approve(req, actor=world.user(who))
    assert refund_requests.status(req) == "approved"
    assert effects.audit("payments.refund_request_decided")


@pytest.mark.scenario("payments.refund_request")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_a_board_member_never_asks_for_a_refund_on_their_own_home(world, effects, who):
    from payments import refund_requests

    payment = _online_payment(world, owner=who)
    with pytest.raises(refund_requests.RefundRequestError):
        refund_requests.propose(
            payment, account_cents=M, reason="Own home (persona)", actor=world.user(who)
        )
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("payments.refund_request")
@pytest.mark.parametrize(
    "who",
    ["manager", "auditor", "sole_owner", "arc_reviewer", "sysadmin", "tenant", "committee_chair"],
)
def test_nobody_off_the_board_asks_for_or_approves_a_refund(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from payments import refund_requests

    payment = _online_payment(world)
    effects.mark()
    with pytest.raises(PermissionDenied):
        refund_requests.propose(payment, account_cents=M, reason="Persona", actor=world.user(who))
    assert effects.nothing_changed(), effects.changes()
    req = refund_requests.propose(
        payment, account_cents=M, reason="Persona", actor=world.user("secretary")
    )
    effects.mark()
    with pytest.raises((PermissionDenied, refund_requests.RefundRequestError)):
        refund_requests.approve(req, actor=world.user(who))
    assert refund_requests.status(req) == "waiting", f"{who} approved the refund"
    assert effects.nothing_changed(), effects.changes()
